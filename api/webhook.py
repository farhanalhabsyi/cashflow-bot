"""Vercel Python Serverless Function (FastAPI) untuk Webhook Bot Telegram Cashflow."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from telegram import Update

# Pastikan root proyek berada di sys.path agar modul bot/database/ai_parser dapat diimpor di Vercel
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

load_dotenv()

import bot  # noqa: E402
import database  # noqa: E402

logger = logging.getLogger("cashflow_webhook")

app = FastAPI(title="Cashflow Telegram Bot Webhook")

_db_initialized = False


def _ensure_db_initialized() -> None:
    """Inisialisasi skema database sekali per warm instance serverless."""
    global _db_initialized
    if not _db_initialized:
        database.init_db()
        _db_initialized = True


@app.get("/")
@app.get("/api/webhook")
@app.get("/api/webhook/")
async def health_check() -> dict[str, str]:
    """Endpoint health-check untuk memastikan webhook aktif."""
    return {"status": "ok", "message": "Bot Cashflow aktif"}


@app.post("/")
@app.post("/api/webhook")
@app.post("/api/webhook/")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Menerima dan memproses update webhook JSON dari Telegram secara async."""
    expected_secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
    if expected_secret and x_telegram_bot_api_secret_token != expected_secret:
        raise HTTPException(status_code=403, detail="Invalid webhook secret token")

    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not telegram_token or telegram_token == "your_telegram_bot_token_here":
        logger.error("TELEGRAM_BOT_TOKEN belum diatur di environment variables.")
        raise HTTPException(status_code=500, detail="TELEGRAM_BOT_TOKEN belum dikonfigurasi")

    try:
        payload = await request.json()
    except Exception as exc:
        logger.warning("Payload JSON webhook tidak valid: %s", exc)
        raise HTTPException(status_code=400, detail="Payload JSON tidak valid") from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Payload webhook harus berupa JSON object")

    try:
        _ensure_db_initialized()
    except Exception:
        logger.exception("Gagal menginisialisasi database.")
        raise HTTPException(status_code=500, detail="Gagal menginisialisasi database")

    ptb_app = bot.build_application(telegram_token, register_commands=False)
    await ptb_app.initialize()
    try:
        update = Update.de_json(payload, ptb_app.bot)
        if update is not None:
            await ptb_app.process_update(update)
    except Exception:
        logger.exception("Terjadi error saat memproses update Telegram.")
        # Tetap kembalikan 200 OK agar Telegram tidak mengulang-ulang update yang bermasalah
        return {"ok": False, "error": "failed_to_process_update"}
    finally:
        await ptb_app.shutdown()

    return {"ok": True}
