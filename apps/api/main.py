import asyncio
from contextlib import asynccontextmanager
import logging
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

import auth
from routers import stocks, portfolio, health, chatbot, alerts, analyzer, sentiment, chat, account

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Best-effort JWKS prefetch; a failure only logs a WARNING (login-verification rule 13)
    await asyncio.to_thread(auth.prefetch_jwks)
    try:   # launch-checklist reminder only (BATCH_INDIANAPI_CYCLE_CAP vs the chat); never blocks startup
        from agent import chat_config
        _w = chat_config.launch_cap_warning()
        if _w:
            logger.warning(_w)
    except Exception as e:
        logger.warning(f"launch cap check skipped: {type(e).__name__}")
    # Non-blocking schema validation on startup
    try:
        import models
        from database import engine
        models.Base.metadata.create_all(bind=engine)
        logger.info("Database schema validated successfully.")
    except Exception as e:
        logger.warning(f"Database schema initialization warning: {e}")
    yield

app = FastAPI(title="Finwerse API", version="1.0.0", lifespan=lifespan)

# Enable CORS for web/mobile apps
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], # In production, restrict this to your actual app domains
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# "Has it changed?" for the app's read endpoints: an empty 304 when the app already has this exact answer
# (services/etag.py; the chat's streaming routes are never touched).
from services.etag import ETagMiddleware  # noqa: E402
app.add_middleware(ETagMiddleware)

# Smaller answers on mobile data (owner 2026-12-25): gzip for answers of 1 KB or more. Added last, so it is the outer layer and
# the ETag is still taken from the plain answer. The chat routes stream live (text/event-stream) and this Starlette version would
# compress (and so hold back) a stream, so they are left out.
from services.compression import SelectiveGZipMiddleware  # noqa: E402
app.add_middleware(SelectiveGZipMiddleware, minimum_size=1000)

app.include_router(stocks.router)
app.include_router(portfolio.router)
app.include_router(health.router)
app.include_router(chatbot.router)
app.include_router(alerts.router)
app.include_router(analyzer.router)
app.include_router(sentiment.router)
app.include_router(chat.router)   # /chat/*: 404 unless CHAT_V2_ENABLED
app.include_router(account.router)   # DELETE /account (served whatever CHAT_V2_ENABLED says)


@app.get("/")
def health_check():
    return {"status": "healthy"}
