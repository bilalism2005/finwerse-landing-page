"""Developer probe for strict login-token verification
(spec/capabilities/login-verification.md, rules 1-33 and its Success Criteria).

Run directly: `python verify_login_verification.py` from apps/api (needs the
`cryptography` package from requirements.txt).
No database, no network: a local ES256 key pair is generated at run time, the
JWKS fetch is stubbed, the clock is fake, and every secret/subject is a value
generated at run time. Exit code 1 on any failure.
"""
import ast
import base64
import hashlib
import hmac
import importlib.util
import json
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

# Set before importing auth (auth validates its config at import, like database.py).
TEST_URL = "https://test-project.supabase.co"
os.environ["SUPABASE_URL"] = TEST_URL
os.environ.pop("SUPABASE_JWT_SECRET", None)
os.environ.pop("AUTH_MODE", None)

import httpx  # noqa: E402
import jwt  # noqa: E402
from fastapi import Depends, FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import auth  # noqa: E402

failures = []


def check(label, condition):
    print(f"[{'PASS' if condition else 'FAIL'}] {label}")
    if not condition:
        failures.append(label)


# ---------------------------------------------------------------- helpers
ISSUER = TEST_URL + "/auth/v1"
SECRET = secrets.token_urlsafe(48)  # generated at run time, never a real secret
NOW = lambda: int(time.time())  # noqa: E731 (PyJWT checks exp against real time)


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwk_of(public_key, kid, **extra):
    n = public_key.public_numbers()
    jwk = {"kty": "EC", "crv": "P-256", "alg": "ES256", "use": "sig", "kid": kid,
           "x": b64u(n.x.to_bytes(32, "big")), "y": b64u(n.y.to_bytes(32, "big")), "key_ops": ["verify"]}
    jwk.update(extra)
    return jwk


def pem_private(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def pem_public(key):
    return key.public_key().public_bytes(serialization.Encoding.PEM,
                                         serialization.PublicFormat.SubjectPublicKeyInfo)


KEY1 = ec.generate_private_key(ec.SECP256R1())
KEY2 = ec.generate_private_key(ec.SECP256R1())
KEY_P384 = ec.generate_private_key(ec.SECP384R1())
KEY_RSA = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID1, KID2, KID_P384, KID_RSA = (str(uuid.uuid4()) for _ in range(4))
SUB = str(uuid.uuid4())


def rsa_jwk(key, kid):
    n = key.public_key().public_numbers()
    return {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": kid,
            "n": b64u(n.n.to_bytes(256, "big")), "e": b64u(n.e.to_bytes(3, "big"))}


def p384_jwk(key, kid):
    n = key.public_key().public_numbers()
    return {"kty": "EC", "crv": "P-384", "alg": "ES384", "use": "sig", "kid": kid,
            "x": b64u(n.x.to_bytes(48, "big")), "y": b64u(n.y.to_bytes(48, "big"))}


DOC_V1 = {"keys": [jwk_of(KEY1.public_key(), KID1), rsa_jwk(KEY_RSA, KID_RSA), p384_jwk(KEY_P384, KID_P384)]}
DOC_V2 = {"keys": DOC_V1["keys"] + [jwk_of(KEY2.public_key(), KID2)]}

ALL_TOKENS = []  # every token minted, to prove none reaches a log line


def claims(**over):
    c = {"sub": SUB, "aud": "authenticated", "iss": ISSUER, "exp": NOW() + 3600, "iat": NOW()}
    c.update(over)
    return {k: v for k, v in c.items() if v is not ...}  # `...` removes a claim


def es256(key=None, kid=KID1, **over):
    key = key or KEY1
    headers = {"kid": kid} if kid else {}
    t = jwt.encode(claims(**over), pem_private(key), algorithm="ES256", headers=headers)
    ALL_TOKENS.append(t)
    return t


def forge(header, payload, signature=b"", key=None):
    """Hand-built token (for alg values PyJWT refuses to emit)."""
    h = b64u(json.dumps(header).encode())
    p = b64u(json.dumps(payload).encode())
    if key is not None:
        sig = b64u(hmac.new(key, f"{h}.{p}".encode(), hashlib.sha256).digest())
    else:
        sig = b64u(signature) if signature else ""
    t = f"{h}.{p}.{sig}"
    ALL_TOKENS.append(t)
    return t


def hs256(secret=SECRET, **over):
    t = jwt.encode(claims(**over), secret, algorithm="HS256")
    ALL_TOKENS.append(t)
    return t


def tamper_signature(token):
    h, p, s = token.split(".")
    i = len(s) // 2
    s = s[:i] + ("A" if s[i] != "A" else "B") + s[i + 1:]
    t = f"{h}.{p}.{s}"
    ALL_TOKENS.append(t)
    return t


def tamper_payload(token):
    h, p, s = token.split(".")
    body = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    body["sub"] = str(uuid.uuid4())
    t = f"{h}.{b64u(json.dumps(body).encode())}.{s}"
    ALL_TOKENS.append(t)
    return t


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


capture = Capture()
auth.logger.addHandler(capture)
auth.logger.setLevel(logging.DEBUG)
auth.logger.propagate = False


class Env:
    """Stubbed JWKS endpoint, fake clock, and a fresh auth configuration."""

    def __init__(self, doc=DOC_V1, secret=None, mode=None, fail_first=False, prefetch=True):
        self.doc = doc
        self.fail = fail_first
        self.calls = 0
        self.t = 1000.0
        self.delay = 0.0
        env = {"SUPABASE_URL": TEST_URL}
        if secret:
            env["SUPABASE_JWT_SECRET"] = secret
        if mode:
            env["AUTH_MODE"] = mode
        auth.configure(env)
        auth._clock = lambda: self.t
        auth._fetch_jwks_document = self._fetch
        if prefetch:
            auth.prefetch_jwks()
        capture.lines.clear()

    def _fetch(self, url):
        self.calls += 1
        assert url == TEST_URL + "/auth/v1/.well-known/jwks.json", "wrong JWKS URL"
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise httpx.ConnectTimeout("stub: unreachable")
        if not isinstance(self.doc, dict):
            raise ValueError("stub: bad body")
        return self.doc


def reason_of(token):
    try:
        auth.verify_token(token)
        return None
    except auth.AuthError as e:
        return e.reason


def accepted_sub(token):
    try:
        return auth.verify_token(token)
    except auth.AuthError:
        return None


# ------------------------------------------------- tiny app for dependency tests
app = FastAPI()


@app.get("/req")
def _req(user: str = Depends(auth.get_current_user)):
    return {"user": user}


@app.get("/opt")
def _opt(user: str = Depends(auth.get_current_user_optional)):
    return {"user": user}


client = TestClient(app)


def call(path, token=None, scheme="Bearer"):
    headers = {"Authorization": f"{scheme} {token}"} if token is not None else {}
    return client.get(path, headers=headers)


def reject_lines():
    return [l for l in capture.lines if l.startswith("AUTH_REJECT")]


# ======================================================================
print("== valid / expiry / claims ==")
e = Env()
check("valid ES256 token accepted, returns its sub", accepted_sub(es256()) == SUB)
check("expired beyond leeway -> expired", reason_of(es256(exp=NOW() - 60)) == "expired")
check("5 s past exp (inside 10 s leeway) still accepted", accepted_sub(es256(exp=NOW() - 5)) == SUB)
check("wrong issuer -> claim_invalid", reason_of(es256(iss="https://evil.example/auth/v1")) == "claim_invalid")
check("issuer with trailing slash -> claim_invalid", reason_of(es256(iss=ISSUER + "/")) == "claim_invalid")
check("wrong audience -> claim_invalid", reason_of(es256(aud="anon")) == "claim_invalid")
check("missing aud -> claim_invalid", reason_of(es256(aud=...)) == "claim_invalid")
check("aud list containing 'authenticated' plus another -> claim_invalid",
      reason_of(es256(aud=["authenticated", "other"])) == "claim_invalid")
check("missing sub -> claim_invalid", reason_of(es256(sub=...)) == "claim_invalid")
check("empty sub -> claim_invalid", reason_of(es256(sub="")) == "claim_invalid")
check("non-string sub -> claim_invalid", reason_of(es256(sub=12345)) == "claim_invalid")
check("missing exp -> rejected (claim_invalid)", reason_of(es256(exp=...)) == "claim_invalid")
check("missing iss -> claim_invalid", reason_of(es256(iss=...)) == "claim_invalid")
check("nbf in the future -> rejected", reason_of(es256(nbf=NOW() + 3600)) == "claim_invalid")

print("== signature ==")
good = es256()
check("tampered signature -> signature_invalid", reason_of(tamper_signature(good)) == "signature_invalid")
check("payload changed after signing -> signature_invalid", reason_of(tamper_payload(good)) == "signature_invalid")
check("token signed by a different EC key under a known kid -> signature_invalid",
      reason_of(es256(key=KEY2, kid=KID1)) == "signature_invalid")
check("tampered token never yields its sub", accepted_sub(tamper_signature(good)) is None)

print("== algorithm allowlist ==")
hdr_none = {"alg": "none", "typ": "JWT"}
check("alg none with empty signature part -> alg_not_allowed", reason_of(forge(hdr_none, claims())) == "alg_not_allowed")
check("alg none with no signature part at all -> alg_not_allowed",
      reason_of(forge(hdr_none, claims()).rsplit(".", 1)[0]) == "alg_not_allowed")
check("alg none with a junk signature -> alg_not_allowed",
      reason_of(forge(hdr_none, claims(), signature=b"junk")) == "alg_not_allowed")
check("alg 'None' (case variant) -> alg_not_allowed", reason_of(forge({"alg": "None"}, claims())) == "alg_not_allowed")
check("RS256 -> alg_not_allowed", reason_of(forge({"alg": "RS256", "kid": KID_RSA}, claims(), b"x")) == "alg_not_allowed")
check("HS384 -> alg_not_allowed", reason_of(forge({"alg": "HS384"}, claims(), key=SECRET.encode())) == "alg_not_allowed")
check("ES384 -> alg_not_allowed", reason_of(forge({"alg": "ES384", "kid": KID1}, claims(), b"x")) == "alg_not_allowed")
check("header without alg -> alg_not_allowed", reason_of(forge({"kid": KID1}, claims(), b"x")) == "alg_not_allowed")
check("non-string alg -> alg_not_allowed", reason_of(forge({"alg": ["ES256"], "kid": KID1}, claims(), b"x")) == "alg_not_allowed")
for label, tok in [("empty string", ""), ("not base64 header", "!!!.x.y"), ("header not JSON", b64u(b"nope") + ".x.y"),
                   ("header is a JSON list", b64u(b"[1]") + ".x.y"), ("one segment", "abc"),
                   ("two segments (ES256)", forge({"alg": "ES256", "kid": KID1}, claims()).rsplit(".", 1)[0])]:
    check(f"malformed token ({label}) -> malformed_token", reason_of(tok) == "malformed_token")

print("== HS256 (legacy, secret-gated) and algorithm confusion ==")
check("HS256 token when only the JWKS is configured -> alg_not_allowed", reason_of(hs256()) == "alg_not_allowed")
e = Env(secret=SECRET)
check("HS256 with the right secret when configured -> accepted", accepted_sub(hs256()) == SUB)
check("HS256 with the wrong secret -> signature_invalid", reason_of(hs256(secret=secrets.token_urlsafe(48))) == "signature_invalid")
check("HS256 right secret, wrong aud -> claim_invalid", reason_of(hs256(aud="anon")) == "claim_invalid")
check("HS256 right secret, wrong iss -> claim_invalid", reason_of(hs256(iss="https://evil.example/auth/v1")) == "claim_invalid")
check("HS256 right secret, missing sub -> claim_invalid", reason_of(hs256(sub=...)) == "claim_invalid")
check("HS256 right secret, expired -> expired", reason_of(hs256(exp=NOW() - 60)) == "expired")
check("HS256 right secret, tampered payload -> signature_invalid", reason_of(tamper_payload(hs256())) == "signature_invalid")
pub_pem = pem_public(KEY1)
confused = forge({"alg": "HS256", "typ": "JWT"}, claims(), key=pub_pem)
check("HS256 signed with the JWKS public key bytes as secret (secret configured) -> rejected",
      reason_of(confused) == "signature_invalid")
e = Env()
check("HS256 signed with the JWKS public key bytes as secret (no secret) -> alg_not_allowed",
      reason_of(forge({"alg": "HS256", "typ": "JWT"}, claims(), key=pub_pem)) == "alg_not_allowed")
check("ES256 token with kid naming an RSA key -> rejected (kid_unknown)",
      reason_of(forge({"alg": "ES256", "kid": KID_RSA}, claims(), b"x" * 64)) == "kid_unknown")
p384_as_es256 = forge({"alg": "ES256", "kid": KID_P384}, claims(), b"x" * 64)
check("ES256-labelled token naming the P-384 key -> kid_unknown", reason_of(p384_as_es256) == "kid_unknown")
check("ES256 token without kid -> kid_missing", reason_of(es256(kid=None)) == "kid_missing")
check("JWKS key with a private part ('d') is ignored",
      auth._parse_jwks({"keys": [jwk_of(KEY1.public_key(), "k1"), jwk_of(KEY2.public_key(), "k2", d="AAAA")]}).keys() == {"k1"})
check("JWKS key with use != sig is ignored",
      auth._parse_jwks({"keys": [jwk_of(KEY1.public_key(), "k1"), jwk_of(KEY2.public_key(), "k2", use="enc")]}).keys() == {"k1"})

print("== unknown kid / refresh rate limit ==")
e = Env()
check("startup prefetch made exactly one fetch", e.calls == 1)
for _ in range(50):
    reason_of(es256())
check("50 valid tokens within the TTL cause no extra fetch", e.calls == 1)
t2 = es256(key=KEY2, kid=KID2)
check("unknown kid -> kid_unknown", reason_of(t2) == "kid_unknown")
check("unknown kid triggered exactly one JWKS refresh", e.calls == 2)
e.t += 10
check("second unknown-kid token within 60 s: no further fetch", reason_of(es256(key=KEY2, kid=KID2)) == "kid_unknown" and e.calls == 2)
for i in range(30):
    reason_of(es256(key=KEY2, kid=str(uuid.uuid4())))
check("30 random-kid tokens within 60 s: still no further fetch (no refresh storm)", e.calls == 2)
e.doc = DOC_V2  # rotation: new key published
e.t += 61
check("after the interval a rotated-in kid is fetched and accepted", accepted_sub(es256(key=KEY2, kid=KID2)) == SUB and e.calls == 3)
check("old kid still accepted after rotation", accepted_sub(es256()) == SUB)
check("kid still unknown after the refresh -> kid_unknown", reason_of(es256(key=KEY2, kid=str(uuid.uuid4()))) == "kid_unknown")

e = Env()
e.delay = 0.05
before = e.calls
results = []
tokens = [es256(key=KEY2, kid=str(uuid.uuid4())) for _ in range(20)]
threads = [threading.Thread(target=lambda tk=tk: results.append(reason_of(tk))) for tk in tokens]
[t.start() for t in threads]
[t.join() for t in threads]
check("20 concurrent unknown-kid requests share at most one refresh", e.calls - before == 1)
check("all 20 concurrent unknown-kid requests rejected kid_unknown", results.count("kid_unknown") == 20)

print("== JWKS TTL, failures, malformed documents ==")
e = Env()
e.t += auth.JWKS_CACHE_TTL_SECONDS + 1
check("cache older than TTL is refreshed on next use", accepted_sub(es256()) == SUB and e.calls == 2)
e.fail = True
e.t += auth.JWKS_CACHE_TTL_SECONDS + 1
capture.lines.clear()
check("fetch failing with a good cache: valid token still accepted", accepted_sub(es256()) == SUB)
check("... and the failure is logged as jwks_refresh_failed",
      any("reason=jwks_refresh_failed" in l for l in capture.lines))
calls_after = e.calls
for _ in range(20):
    reason_of(es256())
check("... failed TTL refresh is not retried on every request", e.calls == calls_after)
check("... failure is counted", auth._stats.reasons["jwks_refresh_failed"] >= 1)
for label, bad in [("not an object", ["x"]), ("no keys list", {"nope": 1}), ("empty keys", {"keys": []}),
                   ("only non-EC keys", {"keys": [rsa_jwk(KEY_RSA, KID_RSA)]}), ("garbage key", {"keys": [{"kty": "EC", "crv": "P-256", "kid": "k", "x": "!", "y": "!"}]})]:
    e = Env()
    e.doc = bad
    e.t += auth.JWKS_CACHE_TTL_SECONDS + 1
    check(f"malformed JWKS ({label}) never replaces a good cache", accepted_sub(es256()) == SUB)

e = Env(fail_first=True)
e.fail = True
auth._jwks = auth._JwksCache(auth._settings.jwks_url)  # cold start with the endpoint down
auth.prefetch_jwks()
check("... as a WARNING", any(l.startswith("AUTH_EVENT") for l in capture.lines))
check("no cache: ES256 token -> jwks_unavailable", reason_of(es256()) == "jwks_unavailable")
check("no cache: process still serves anonymous requests",
      call("/opt").json() == {"user": "anonymous"} and call("/opt", es256()).json() == {"user": "anonymous"})
e.doc = DOC_V1
e.fail = False
e.t += 61
check("endpoint recovers: later request fetches and is accepted", accepted_sub(es256()) == SUB)
e = Env(secret=SECRET, prefetch=False)
e.fail = True
check("no cache: HS256 with configured secret still verifies", accepted_sub(hs256()) == SUB)

print("== fetch uses the configured timeout, public URL, no credentials ==")
seen = {}


class _Resp:
    content = json.dumps(DOC_V1).encode()

    def raise_for_status(self):
        pass

    def json(self):
        return json.loads(self.content)


real_get = httpx.get


def fake_get(url, **kw):
    seen["url"], seen["kw"] = url, kw
    return _Resp()


httpx.get = fake_get
try:
    # configure() above replaced the module attribute with the stub; load a fresh copy for the real fetcher
    fresh = importlib.util.spec_from_file_location("auth_fresh_for_fetch", "auth.py")
    mod = importlib.util.module_from_spec(fresh)
    fresh.loader.exec_module(mod)
    mod._fetch_jwks_document(TEST_URL + "/auth/v1/.well-known/jwks.json")
finally:
    httpx.get = real_get
check("fetch timeout is 3 s", seen["kw"].get("timeout") == 3)
check("fetch does not follow redirects", seen["kw"].get("follow_redirects") is False)
check("fetch sends no credentials/headers", not seen["kw"].get("headers") and not seen["kw"].get("auth"))
check("fetch URL is SUPABASE_URL + /auth/v1/.well-known/jwks.json", seen["url"] == TEST_URL + "/auth/v1/.well-known/jwks.json")
check("constants match the spec", (auth.JWKS_CACHE_TTL_SECONDS, auth.JWKS_UNKNOWN_KID_REFRESH_MIN_SECONDS,
                                   auth.JWKS_FETCH_TIMEOUT_SECONDS, auth.JWT_LEEWAY_SECONDS, auth.EXPECTED_AUDIENCE)
      == (600, 60, 3, 10, "authenticated"))

print("== required vs optional dependencies ==")
e = Env()
bad_tokens = {
    "expired": es256(exp=NOW() - 60), "wrong iss": es256(iss="https://evil.example/auth/v1"),
    "wrong aud": es256(aud="anon"), "missing aud": es256(aud=...), "missing sub": es256(sub=...),
    "empty sub": es256(sub=""), "missing exp": es256(exp=...),
    "tampered signature": tamper_signature(es256()), "tampered payload": tamper_payload(es256()),
    "alg none": forge(hdr_none, claims()), "alg none no sig": forge(hdr_none, claims()).rsplit(".", 1)[0],
    "RS256": forge({"alg": "RS256", "kid": KID_RSA}, claims(), b"x"), "HS384": forge({"alg": "HS384"}, claims(), key=SECRET.encode()),
    "no alg": forge({"kid": KID1}, claims(), b"x"), "HS256 no secret": hs256(),
    "unknown kid": es256(key=KEY2, kid=KID2), "no kid": es256(kid=None), "garbage": "not-a-token",
}
check("valid token: required returns sub", call("/req", es256()).json() == {"user": SUB})
check("valid token: optional returns sub", call("/opt", es256()).json() == {"user": SUB})
r = call("/req")
check("required, missing token -> 401 generic body + WWW-Authenticate",
      r.status_code == 401 and r.json() == {"detail": "Not authenticated"} and r.headers.get("www-authenticate") == "Bearer")
r = call("/req", "abc", scheme="Basic")
check("required, non-Bearer scheme -> 401", r.status_code == 401 and r.json() == {"detail": "Not authenticated"})
check("optional, missing token -> anonymous and no reject log",
      (capture.lines.clear() or True) and call("/opt").json() == {"user": "anonymous"} and not reject_lines())
for label, tok in bad_tokens.items():
    capture.lines.clear()
    r = call("/req", tok)
    ok = (r.status_code == 401 and r.json() == {"detail": "Not authenticated"} and r.headers.get("www-authenticate") == "Bearer"
          and len(reject_lines()) == 1)
    check(f"required, {label}: 401, generic body, one reason code logged", ok)
    capture.lines.clear()
    r = call("/opt", tok)
    check(f"optional, {label}: anonymous, one reason code logged",
          r.status_code == 200 and r.json() == {"user": "anonymous"} and len(reject_lines()) == 1)
tampered_with_sub = tamper_signature(es256(sub=SUB))
check("no fallback: tampered token carrying a valid-looking sub is not served as that sub",
      call("/opt", tampered_with_sub).json() == {"user": "anonymous"} and call("/req", tampered_with_sub).status_code == 401)

print("== startup check ==")
def start_error(env):
    try:
        auth.load_settings(env)
        return None
    except RuntimeError as ex:
        return str(ex)


leak = secrets.token_urlsafe(40)
for label, env in [("SUPABASE_URL unset", {"SUPABASE_JWT_SECRET": leak}), ("SUPABASE_URL blank", {"SUPABASE_URL": "  ", "SUPABASE_JWT_SECRET": leak}),
                   ("non-https non-local", {"SUPABASE_URL": "http://x.supabase.co", "SUPABASE_JWT_SECRET": leak}),
                   ("not a URL", {"SUPABASE_URL": "x.supabase.co", "SUPABASE_JWT_SECRET": leak}),
                   ("userinfo in URL", {"SUPABASE_URL": "https://u:p@x.supabase.co", "SUPABASE_JWT_SECRET": leak}),
                   ("AUTH_MODE unknown", {"SUPABASE_URL": TEST_URL, "AUTH_MODE": "off", "SUPABASE_JWT_SECRET": leak})]:
    msg = start_error(env)
    check(f"startup refused: {label}; message has no secret", msg is not None and leak not in msg)
check("only SUPABASE_URL set (no secret) starts, enforce, no secret", (lambda s: s.mode == "enforce" and s.jwt_secret is None)(auth.load_settings({"SUPABASE_URL": TEST_URL})))
check("trailing slash stripped from issuer and JWKS URL", (lambda s: s.issuer == ISSUER and s.jwks_url == TEST_URL + "/auth/v1/.well-known/jwks.json")(auth.load_settings({"SUPABASE_URL": TEST_URL + "/"})))
check("http://localhost allowed for local development", start_error({"SUPABASE_URL": "http://localhost:54321"}) is None and start_error({"SUPABASE_URL": "http://127.0.0.1:54321"}) is None)
check("AUTH_MODE blank behaves as enforce", auth.load_settings({"SUPABASE_URL": TEST_URL, "AUTH_MODE": ""}).mode == "enforce")
check("AUTH_MODE=shadow accepted", auth.load_settings({"SUPABASE_URL": TEST_URL, "AUTH_MODE": "shadow"}).mode == "shadow")

sub_env = {k: v for k, v in os.environ.items() if k not in ("SUPABASE_URL", "AUTH_MODE")}
sub_env["SUPABASE_JWT_SECRET"] = leak
proc = subprocess.run([sys.executable, "-c", "import auth"], env=sub_env, capture_output=True, text=True, timeout=120)
check("importing auth with SUPABASE_URL unset refuses to start (non-zero exit)", proc.returncode != 0 and "SUPABASE_URL" in proc.stderr)
check("... and its output contains no secret", leak not in proc.stderr and leak not in proc.stdout)
sub_env["SUPABASE_URL"] = TEST_URL
sub_env.pop("SUPABASE_JWT_SECRET")
proc = subprocess.run([sys.executable, "-c", "import auth"], env=sub_env, capture_output=True, text=True, timeout=120)
check("importing auth with only SUPABASE_URL set starts", proc.returncode == 0)

print("== shadow vs enforce ==")
e = Env(secret=SECRET)
check("AUTH_MODE unset -> enforce", auth._settings.mode == "enforce")
legacy_only = hs256(aud="anon")  # legacy accepts (aud unchecked), strict rejects
r = call("/req", legacy_only)
check("enforce: legacy-acceptable but non-compliant token gets 401", r.status_code == 401)
check("enforce: no AUTH_SHADOW lines", not any(l.startswith("AUTH_SHADOW") for l in capture.lines))
capture.lines.clear()
e = Env(secret=SECRET, mode="shadow")
good_es = es256()
unsigned = forge({"alg": "ES256", "kid": KID1}, claims(), b"x" * 64)  # signature junk, valid-looking sub
capture.lines.clear()
r = call("/req", good_es)
shadow_lines = [l for l in capture.lines if l.startswith("AUTH_SHADOW")]
check("shadow: valid ES256 served, one pair line legacy=accepted strict=accepted",
      r.json() == {"user": SUB} and shadow_lines == ["AUTH_SHADOW legacy=accepted strict=accepted reason=none"])
capture.lines.clear()
r = call("/req", legacy_only)
shadow_lines = [l for l in capture.lines if l.startswith("AUTH_SHADOW")]
check("shadow: legacy-accepted/strict-rejected token still served as today, pair line shows the reason",
      r.json() == {"user": SUB} and shadow_lines == ["AUTH_SHADOW legacy=accepted strict=rejected reason=claim_invalid"])
capture.lines.clear()
r = call("/req", tamper_signature(good_es))
shadow_lines = [l for l in capture.lines if l.startswith("AUTH_SHADOW")]
check("shadow: tampered token served by the legacy path, logged strict=rejected reason=signature_invalid",
      r.status_code == 200 and shadow_lines == ["AUTH_SHADOW legacy=accepted strict=rejected reason=signature_invalid"])
capture.lines.clear()
r = call("/req", "garbage")
shadow_lines = [l for l in capture.lines if l.startswith("AUTH_SHADOW")]
check("shadow: garbage token -> 401 and legacy=rejected strict=rejected",
      r.status_code == 401 and shadow_lines == ["AUTH_SHADOW legacy=rejected strict=rejected reason=malformed_token"])
capture.lines.clear()
check("shadow: optional endpoint without a token is anonymous and logs no pair",
      call("/opt").json() == {"user": "anonymous"} and not [l for l in capture.lines if l.startswith("AUTH_SHADOW")])
capture.lines.clear()
auth.configure({"SUPABASE_URL": TEST_URL, "AUTH_MODE": "shadow"})
check("shadow startup WARNING is logged", any("AUTH_MODE=shadow" in l for l in capture.lines))
check("shadow function is the single marked legacy function", auth.LEGACY_FUNCTION_NAME == "_legacy_resolve_user_id_TEMPORARY"
      and hasattr(auth, auth.LEGACY_FUNCTION_NAME))

print("== counters and AUTH_SUMMARY ==")
e = Env()
for _ in range(5):
    reason_of(es256())
    call("/req", "garbage")
summaries = [l for l in capture.lines if l.startswith("AUTH_SUMMARY")]
check("many events inside one minute log at most one AUTH_SUMMARY", len(summaries) <= 1)
e.t += 61
call("/req", "garbage")
summaries = [l for l in capture.lines if l.startswith("AUTH_SUMMARY")]
check("a changed counter after a minute logs another AUTH_SUMMARY", len(summaries) == 2)
check("AUTH_SUMMARY format accepted=N rejected=N reasons=...",
      summaries[-1].startswith("AUTH_SUMMARY accepted=") and " rejected=" in summaries[-1] and " reasons=" in summaries[-1])
e.t += 61
quiet = len([l for l in capture.lines if l.startswith("AUTH_SUMMARY")])
check("no counter change -> no summary", quiet == 2)

print("== static no-fallback check (rule 33) ==")
ALLOWED = {("auth.py", auth.LEGACY_FUNCTION_NAME)}  # delete this exception together with shadow mode
DISABLERS = {"verify_signature", "verify_exp", "verify_aud", "verify_iss", "verify_sub", "verify_nbf"}


def scan_source(rel, source):
    """Return (file, enclosing function, problem) for every violation."""
    found = []
    tree = ast.parse(source)

    def visit(node, func):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func = node.name
        if isinstance(node, ast.Attribute) and node.attr in ("get_unverified_claims",):
            found.append((rel, func, "get_unverified_claims"))
        if isinstance(node, ast.Attribute) and node.attr == "get_unverified_header" and os.path.basename(rel) != "auth.py":
            found.append((rel, func, "get_unverified_header outside auth.py"))
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            owner = getattr(getattr(f, "value", None), "id", "")
            if name == "decode" and owner in ("jwt", "pyjwt", "PyJWT"):
                if "algorithms" not in {k.arg for k in node.keywords}:
                    found.append((rel, func, "jwt.decode without algorithms="))
            for kw in node.keywords:
                if kw.arg == "options" and isinstance(kw.value, ast.Dict):
                    for k, v in zip(kw.value.keys, kw.value.values):
                        if isinstance(k, ast.Constant) and k.value in DISABLERS and isinstance(v, ast.Constant) and v.value is False:
                            found.append((rel, func, f"options disables {k.value}"))
        for child in ast.iter_child_nodes(node):
            visit(child, func)

    visit(tree, None)
    return found


synthetic = '''
import jwt
def a(t): return jwt.decode(t, options={"verify_signature": False})
def b(t, k): return jwt.decode(t, k, algorithms=["HS256"], options={"verify_aud": False})
def c(t): return jwt.get_unverified_header(t)
def d(t): return jwt.api_jwt.PyJWT().get_unverified_claims(t)
def ok(t, k): return jwt.decode(t, k, algorithms=["ES256"], audience="x", options={"require": ["exp"]})
'''
syn = scan_source("routers/x.py", synthetic)
check("scanner flags unverified decode, disabled aud, header read outside auth.py, get_unverified_claims, missing algorithms=",
      {p for _, f, p in syn} >= {"jwt.decode without algorithms=", "options disables verify_signature", "options disables verify_aud",
                                  "get_unverified_header outside auth.py", "get_unverified_claims"}
      and not any(f == "ok" for _, f, _ in syn))

violations = []
scanned = 0
for root, dirs, files in os.walk("."):
    dirs[:] = [d for d in dirs if d not in ("venv", ".venv", "__pycache__", "node_modules")]
    for fn in files:
        if not fn.endswith(".py") or fn.startswith("test_") or fn.startswith("verify_"):
            continue
        rel = os.path.relpath(os.path.join(root, fn)).replace("\\", "/")
        scanned += 1
        with open(os.path.join(root, fn), encoding="utf-8") as fh:
            violations += scan_source(rel, fh.read())
unexpected = [v for v in violations if (v[0], v[1]) not in ALLOWED]
check(f"scanned {scanned} non-test files; no violation outside the single allowed legacy function", unexpected == [])
check("the legacy function is the only exception (and is exactly the marked one)",
      {(v[0], v[1]) for v in violations} <= ALLOWED and all(v[0] == "auth.py" for v in violations))
if unexpected:
    print("   unexpected:", unexpected)
src = open("auth.py", encoding="utf-8").read()
check("legacy function is marked TEMPORARY in the source", "TEMPORARY" in src and src.count("_legacy_resolve_user_id_TEMPORARY(") == 2)

print("== no tokens, claims or secrets in any captured log line ==")
forbidden = set()
for t in ALL_TOKENS:
    forbidden.add(t)
    forbidden.update(seg for seg in t.split(".") if len(seg) >= 8)
forbidden.update([SUB, SECRET, leak, "x" * 30, json.dumps(DOC_V1["keys"][0]["x"]).strip('"'), DOC_V1["keys"][0]["y"]])
# re-run representative accepted and rejected cases with capture on, then scan everything captured
capture.lines.clear()
e = Env(secret=SECRET)
for tok in [es256(), hs256(), es256(exp=NOW() - 60), es256(aud="anon"), tamper_signature(es256()), tamper_payload(es256()),
            hs256(secret=secrets.token_urlsafe(30)), forge(hdr_none, claims()), es256(key=KEY2, kid=KID2), "garbage"]:
    reason_of(tok)
    call("/req", tok)
    call("/opt", tok)
e.fail = True
e.t += 700
reason_of(es256())
auth.configure({"SUPABASE_URL": TEST_URL, "AUTH_MODE": "shadow", "SUPABASE_JWT_SECRET": SECRET})
auth._fetch_jwks_document = lambda url: DOC_V1
for tok in [es256(), tamper_signature(es256())]:
    call("/req", tok)
text = "\n".join(capture.lines)
check(f"{len(capture.lines)} log lines captured", len(capture.lines) > 20)
check("no token, token segment, sub, secret or JWKS key material appears in the logs",
      not any(f in text for f in forbidden))
codes = {"missing_token", "malformed_token", "alg_not_allowed", "kid_missing", "kid_unknown", "jwks_unavailable",
         "jwks_refresh_failed", "signature_invalid", "expired", "claim_invalid", "config_error", "none"}
import re
used = set(re.findall(r"reason=(\w+)", text))
check("every logged reason is from the closed set", used <= codes)
check("every log line is an AUTH_ line or the shadow warning",
      all(l.startswith(("AUTH_REJECT", "AUTH_SUMMARY", "AUTH_SHADOW", "AUTH_EVENT", "AUTH_MODE=shadow")) for l in capture.lines))

print()
if failures:
    print(f"FAILED: {len(failures)} check(s)")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
