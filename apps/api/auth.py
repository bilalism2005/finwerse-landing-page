"""Strict login-token verification (spec/capabilities/login-verification.md).

Fail closed: a token is accepted only after its signature, expiry, audience,
issuer and subject are verified. Nothing here reads claims without verifying
the signature, except the TEMPORARY legacy function used by AUTH_MODE=shadow.
"""
import base64
import binascii
import json
import logging
import os
import threading
import time
from collections import Counter
from dataclasses import dataclass
from typing import Callable, Dict, Optional
from urllib.parse import urlparse

import httpx
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

logger = logging.getLogger(__name__)

JWKS_CACHE_TTL_SECONDS = 600
JWKS_UNKNOWN_KID_REFRESH_MIN_SECONDS = 60
JWKS_FETCH_TIMEOUT_SECONDS = 3
JWKS_MAX_BODY_BYTES = 256 * 1024
JWT_LEEWAY_SECONDS = 10
EXPECTED_AUDIENCE = "authenticated"
SUMMARY_INTERVAL_SECONDS = 60

ALGORITHM_ES256 = "ES256"
ALGORITHM_HS256 = "HS256"
AUTH_MODES = ("enforce", "shadow")

# Closed set of reason codes (rule 16).
REASON_MISSING_TOKEN = "missing_token"
REASON_MALFORMED_TOKEN = "malformed_token"
REASON_ALG_NOT_ALLOWED = "alg_not_allowed"
REASON_KID_MISSING = "kid_missing"
REASON_KID_UNKNOWN = "kid_unknown"
REASON_JWKS_UNAVAILABLE = "jwks_unavailable"
REASON_JWKS_REFRESH_FAILED = "jwks_refresh_failed"
REASON_SIGNATURE_INVALID = "signature_invalid"
REASON_EXPIRED = "expired"
REASON_CLAIM_INVALID = "claim_invalid"
REASON_CONFIG_ERROR = "config_error"

# The one function allowed to read claims without verification. TEMPORARY:
# deleted together with AUTH_MODE/shadow (spec rule 30). The static check in
# verify_login_verification.py allows exactly this name.
LEGACY_FUNCTION_NAME = "_legacy_resolve_user_id_TEMPORARY"

security = HTTPBearer(auto_error=False)
security_optional = HTTPBearer(auto_error=False)


class AuthError(Exception):
    """Carries only a reason code; never token, claim or secret content."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class AuthSettings:
    supabase_url: str
    issuer: str
    jwks_url: str
    jwt_secret: Optional[str]
    mode: str


def load_settings(env=None) -> AuthSettings:
    """Startup check. Raises RuntimeError (message contains no secret)."""
    env = os.environ if env is None else env

    raw_url = (env.get("SUPABASE_URL") or "").strip()
    if not raw_url:
        raise RuntimeError(
            "SUPABASE_URL environment variable is missing! Set it to the project URL "
            "(https://<ref>.supabase.co) in your Render settings or apps/api/.env."
        )
    parsed = urlparse(raw_url)
    host = parsed.hostname or ""
    is_local = parsed.scheme == "http" and host in ("localhost", "127.0.0.1")
    if (
        not (parsed.scheme == "https" or is_local)
        or not host
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise RuntimeError(
            "SUPABASE_URL is invalid: it must be an https URL such as "
            "https://<ref>.supabase.co (http is allowed only for localhost)."
        )
    base = raw_url.rstrip("/")

    mode = (env.get("AUTH_MODE") or "").strip() or "enforce"
    if mode not in AUTH_MODES:
        raise RuntimeError("AUTH_MODE is invalid: use 'enforce' (default) or 'shadow'.")

    secret = env.get("SUPABASE_JWT_SECRET")
    secret = secret if secret and secret.strip() else None

    return AuthSettings(
        supabase_url=base,
        issuer=base + "/auth/v1",
        jwks_url=base + "/auth/v1/.well-known/jwks.json",
        jwt_secret=secret,
        mode=mode,
    )


# --------------------------------------------------------------------------
# Counters and logging (rules 15-17). Never log tokens, claims or secrets.
# --------------------------------------------------------------------------
class _Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.accepted = 0
        self.rejected = 0
        self.reasons: Counter = Counter()
        self.shadow: Counter = Counter()
        self.dirty = False
        self.last_summary: Optional[float] = None

    def maybe_summary(self, now: float) -> None:
        if not self.dirty:
            return
        if self.last_summary is not None and now - self.last_summary < SUMMARY_INTERVAL_SECONDS:
            return
        self.last_summary = now
        self.dirty = False
        reasons = ",".join(f"{k}:{v}" for k, v in sorted(self.reasons.items())) or "none"
        line = f"AUTH_SUMMARY accepted={self.accepted} rejected={self.rejected} reasons={reasons}"
        if self.shadow:
            shadow = ",".join(f"{k}:{v}" for k, v in sorted(self.shadow.items()))
            line += f" shadow={shadow}"
        logger.info(line)


_clock: Callable[[], float] = time.monotonic
_stats = _Stats()


def _count_accepted() -> None:
    with _stats.lock:
        _stats.accepted += 1
        _stats.dirty = True
        _stats.maybe_summary(_clock())


def _count_reason(reason: str, rejected: bool = True) -> None:
    with _stats.lock:
        if rejected:
            _stats.rejected += 1
        _stats.reasons[reason] += 1
        _stats.dirty = True
        _stats.maybe_summary(_clock())


def _log_rejection(reason: str) -> None:
    _count_reason(reason)
    logger.warning("AUTH_REJECT reason=%s", reason)


def _log_shadow(legacy_ok: bool, strict_reason: Optional[str]) -> None:
    legacy = "accepted" if legacy_ok else "rejected"
    strict = "accepted" if strict_reason is None else "rejected"
    reason = strict_reason or "none"
    with _stats.lock:
        _stats.shadow[f"legacy={legacy}/strict={strict}"] += 1
        if strict_reason is None:
            _stats.accepted += 1
        else:
            _stats.rejected += 1
            _stats.reasons[reason] += 1
        _stats.dirty = True
        _stats.maybe_summary(_clock())
    logger.info("AUTH_SHADOW legacy=%s strict=%s reason=%s", legacy, strict, reason)


# --------------------------------------------------------------------------
# JWKS handling (rules 9-12)
# --------------------------------------------------------------------------
def _fetch_jwks_document(url: str) -> dict:
    """Public document, no credentials, no redirects, short timeout."""
    response = httpx.get(url, timeout=JWKS_FETCH_TIMEOUT_SECONDS, follow_redirects=False)
    response.raise_for_status()
    if len(response.content) > JWKS_MAX_BODY_BYTES:
        raise ValueError("jwks document too large")
    document = response.json()
    if not isinstance(document, dict):
        raise ValueError("jwks document is not an object")
    return document


def _parse_jwks(document: dict) -> Dict[str, object]:
    """Keep only EC P-256 public signing keys (ES256). Others are ignored."""
    keys = document.get("keys")
    if not isinstance(keys, list):
        raise ValueError("jwks has no keys list")
    parsed: Dict[str, object] = {}
    for jwk in keys:
        try:
            if not isinstance(jwk, dict):
                continue
            kid = jwk.get("kid")
            if not isinstance(kid, str) or not kid:
                continue
            if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
                continue
            if "d" in jwk:
                continue
            if "use" in jwk and jwk["use"] != "sig":
                continue
            if "alg" in jwk and jwk["alg"] != ALGORITHM_ES256:
                continue
            parsed[kid] = jwt.algorithms.ECAlgorithm.from_jwk(json.dumps(jwk))
        except Exception:
            continue
    if not parsed:
        raise ValueError("jwks has no usable keys")
    return parsed


class _JwksCache:
    def __init__(self, url: str):
        self.url = url
        self.lock = threading.Lock()
        self.keys: Dict[str, object] = {}
        self.fetched_at: Optional[float] = None
        self.last_forced_refresh: Optional[float] = None
        self.last_ttl_attempt: Optional[float] = None

    def _refresh_locked(self) -> bool:
        try:
            keys = _parse_jwks(_fetch_jwks_document(self.url))
        except Exception as exc:
            logger.warning(
                "AUTH_EVENT reason=%s error_type=%s", REASON_JWKS_REFRESH_FAILED, type(exc).__name__
            )
            _count_reason(REASON_JWKS_REFRESH_FAILED, rejected=False)
            return False
        self.keys = keys
        self.fetched_at = _clock()
        return True

    def prefetch(self) -> bool:
        with self.lock:
            return self._refresh_locked()

    def get_key(self, kid: str):
        with self.lock:
            now = _clock()
            if (
                self.keys
                and self.fetched_at is not None
                and now - self.fetched_at >= JWKS_CACHE_TTL_SECONDS
                and (
                    self.last_ttl_attempt is None
                    or now - self.last_ttl_attempt >= JWKS_UNKNOWN_KID_REFRESH_MIN_SECONDS
                )
            ):
                self.last_ttl_attempt = now
                self._refresh_locked()

            key = self.keys.get(kid)
            if key is not None:
                return key

            if (
                self.last_forced_refresh is None
                or now - self.last_forced_refresh >= JWKS_UNKNOWN_KID_REFRESH_MIN_SECONDS
            ):
                self.last_forced_refresh = now
                self._refresh_locked()
                key = self.keys.get(kid)
                if key is not None:
                    return key

            if not self.keys:
                raise AuthError(REASON_JWKS_UNAVAILABLE)
            raise AuthError(REASON_KID_UNKNOWN)


_settings: AuthSettings
_jwks: _JwksCache


def configure(env=None) -> AuthSettings:
    """(Re)load settings from the environment and reset caches and counters."""
    global _settings, _jwks, _stats
    _settings = load_settings(env)
    _jwks = _JwksCache(_settings.jwks_url)
    _stats = _Stats()
    if _settings.mode == "shadow":
        logger.warning(
            "AUTH_MODE=shadow is active: requests are served by the TEMPORARY legacy path. "
            "Revert to enforce (spec/capabilities/login-verification.md rule 31)."
        )
    return _settings


def prefetch_jwks() -> None:
    """Best-effort startup prefetch; a failure only logs a WARNING."""
    try:
        if not _jwks.prefetch():
            logger.warning(
                "AUTH_EVENT startup JWKS prefetch failed; ES256 tokens are rejected "
                "(%s) until a fetch succeeds.",
                REASON_JWKS_UNAVAILABLE,
            )
    except Exception:
        logger.warning("AUTH_EVENT startup JWKS prefetch failed unexpectedly.")


# --------------------------------------------------------------------------
# Strict verification (rules 1-5)
# --------------------------------------------------------------------------
def _read_header(token: str) -> dict:
    """The only unverified read: the token header (alg, kid)."""
    segments = token.split(".")
    if not segments or not segments[0]:
        raise AuthError(REASON_MALFORMED_TOKEN)
    try:
        segment = segments[0]
        raw = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
        header = json.loads(raw)
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise AuthError(REASON_MALFORMED_TOKEN)
    if not isinstance(header, dict):
        raise AuthError(REASON_MALFORMED_TOKEN)
    return header


def verify_token(token: str) -> str:
    """Return the verified `sub`, or raise AuthError(reason). Fails closed."""
    try:
        settings = _settings
        header = _read_header(token)

        alg = header.get("alg")
        if not (alg == ALGORITHM_ES256 or (alg == ALGORITHM_HS256 and settings.jwt_secret)):
            raise AuthError(REASON_ALG_NOT_ALLOWED)
        if len(token.split(".")) != 3:
            raise AuthError(REASON_MALFORMED_TOKEN)

        if alg == ALGORITHM_ES256:
            kid = header.get("kid")
            if not isinstance(kid, str) or not kid:
                raise AuthError(REASON_KID_MISSING)
            key = _jwks.get_key(kid)
        else:
            key = settings.jwt_secret

        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=[alg],
                audience=EXPECTED_AUDIENCE,
                issuer=settings.issuer,
                leeway=JWT_LEEWAY_SECONDS,
                options={"require": ["exp", "sub", "aud", "iss"]},
            )
        except jwt.ExpiredSignatureError:
            raise AuthError(REASON_EXPIRED)
        except jwt.InvalidSignatureError:
            raise AuthError(REASON_SIGNATURE_INVALID)
        except jwt.InvalidAlgorithmError:
            raise AuthError(REASON_ALG_NOT_ALLOWED)
        except jwt.InvalidKeyError:
            raise AuthError(REASON_CONFIG_ERROR)
        except jwt.DecodeError:
            raise AuthError(REASON_MALFORMED_TOKEN)
        except jwt.InvalidTokenError:
            raise AuthError(REASON_CLAIM_INVALID)

        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise AuthError(REASON_CLAIM_INVALID)
        if claims.get("aud") != EXPECTED_AUDIENCE:
            raise AuthError(REASON_CLAIM_INVALID)
        return sub
    except AuthError:
        raise
    except Exception:
        raise AuthError(REASON_CONFIG_ERROR)


# --------------------------------------------------------------------------
# TEMPORARY legacy behaviour, used only while AUTH_MODE=shadow (rule 24).
# Deleted with shadow (rule 30). The only allowed unverified read of claims.
# --------------------------------------------------------------------------
def _legacy_resolve_user_id_TEMPORARY(token: str) -> Optional[str]:
    secret = _settings.jwt_secret
    if secret:
        try:
            payload = jwt.decode(
                token, secret, algorithms=["HS256"], options={"verify_aud": False}
            )
            user_id = payload.get("sub")
            if user_id:
                return user_id
        except Exception:
            pass
    try:
        unverified = jwt.decode(token, options={"verify_signature": False})
        return unverified.get("sub") or None
    except Exception:
        return None


# --------------------------------------------------------------------------
# FastAPI dependencies
# --------------------------------------------------------------------------
def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _token_from(credentials: Optional[HTTPAuthorizationCredentials]) -> Optional[str]:
    if not credentials or not credentials.credentials:
        return None
    return credentials.credentials


def _resolve(token: Optional[str], required: bool) -> str:
    if _settings.mode == "shadow" and token:
        legacy_user = _legacy_resolve_user_id_TEMPORARY(token)
        try:
            verify_token(token)
            strict_reason = None
        except AuthError as exc:
            strict_reason = exc.reason
        _log_shadow(legacy_user is not None, strict_reason)
        if legacy_user:
            return legacy_user
        if required:
            raise _unauthorized()
        return "anonymous"

    if not token:
        if required:
            _log_rejection(REASON_MISSING_TOKEN)
            raise _unauthorized()
        return "anonymous"

    try:
        user_id = verify_token(token)
    except AuthError as exc:
        _log_rejection(exc.reason)
        if required:
            raise _unauthorized()
        return "anonymous"
    _count_accepted()
    return user_id


def get_current_user_optional(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security_optional),
) -> str:
    return _resolve(_token_from(credentials), required=False)


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> str:
    return _resolve(_token_from(credentials), required=True)


configure()
