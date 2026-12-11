
import os
import json
import hmac
import hashlib
import time
from urllib.parse import parse_qsl
from contextlib import asynccontextmanager

import asyncpg
import httpx
from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware

BOT_TOKEN = os.getenv("BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")

WEB_APP_URL = "https://jhbd707-lgtm.github.io/tavrocoin/"
WEBHOOK_PATH = "/telegram-webhook"

pool = None


def verify_telegram_data(init_data):
    if not BOT_TOKEN or not init_data:
        return None

    try:
        values = dict(parse_qsl(init_data))
        received_hash = values.pop("hash", None)

        if not received_hash:
            return None

        data_check = "\n".join(
            f"{key}={value}"
            for key, value in sorted(values.items())
        )

        secret = hmac.new(
            b"WebAppData",
            BOT_TOKEN.encode(),
            hashlib.sha256
        ).digest()

        calculated = hmac.new(
            secret,
            data_check.encode(),
            hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(calculated, received_hash):
            return None

        auth_date = int(values.get("auth_date", "0"))

        if time.time() - auth_date > 86400:
            return None

        return json.loads(values["user"])

    except (ValueError, KeyError, TypeError):
        return None


async def get_user(init_data):
    user = verify_telegram_data(init_data)

    if not user:
        raise HTTPException(
            status_code=401,
            detail="Telegram authentication failed"
        )

    telegram_id = int(user["id"])

    await pool.execute(
        """
        INSERT INTO users (
            telegram_id, username, first_name
        )
        VALUES ($1, $2, $3)
        ON CONFLICT (telegram_id)
        DO UPDATE SET
            username = EXCLUDED.username,
            first_name = EXCLUDED.first_name
        """,
        telegram_id,
        user.get("username"),
        user.get("first_name", "")
    )

    row = await pool.fetchrow(
        "SELECT * FROM users WHERE telegram_id = $1",
        telegram_id
    )

    elapsed = int(
        (time.time() - row["energy_updated_at"].timestamp()) / 3
    )

    energy = min(
        1000,
        row["energy"] + max(0, elapsed)
    )

    await pool.execute(
        """
        UPDATE users
        SET energy = $1,
            energy_updated_at = NOW()
        WHERE telegram_id = $2
        """,
        energy,
        telegram_id
    )

    return telegram_id, row, energy


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool

    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN topilmadi")

    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL topilmadi")

    database_url = DATABASE_URL.replace(
        "postgres://",
        "postgresql://",
        1
    )

    pool = await asyncpg.create_pool(database_url)

    await pool.execute("""
        CREATE TABLE IF NOT EXISTS users (
            telegram_id BIGINT PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            balance BIGINT NOT NULL DEFAULT 0,
            energy INTEGER NOT NULL DEFAULT 1000,
            total_taps BIGINT NOT NULL DEFAULT 0,
            energy_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)

    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/setWebhook",
            json={
                "url": f"{RENDER_URL}{WEBHOOK_PATH}",
                "drop_pending_updates": True
            }
        )

    yield

    await pool.close()


app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://jhbd707-lgtm.github.io"
    ],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"]
)


@app.get("/")
async def home():
    return {
        "status": "TAVRO COIN is running",
        "database": "connected"
    }


@app.post(WEBHOOK_PATH)
async def telegram_webhook(request: Request):
    update = await request.json()
    message = update.get("message", {})

    text = message.get("text", "")
    chat_id = message.get("chat", {}).get("id")

    if not chat_id:
        return {"ok": True}

    keyboard = None

    if text.startswith("/start"):
        reply = (
            "Добро пожаловать в TAVRO COIN! 🪙\n\n"
            "Собирайте монеты и выполняйте задания!"
        )

        keyboard = {
            "inline_keyboard": [[
                {
                    "text": "🚀 Открыть TAVRO COIN",
                    "web_app": {"url": WEB_APP_URL}
                }
            ]]
        }

    elif text.startswith("/help"):
        reply = (
            "TAVRO COIN 🪙\n\n"
            "/start — Открыть приложение\n"
            "/help — Помощь"
        )

    else:
        reply = "Напишите /start, чтобы открыть приложение."

    payload = {
        "chat_id": chat_id,
        "text": reply
    }

    if keyboard:
        payload["reply_markup"] = keyboard

    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json=payload
        )
        response.raise_for_status()

    return {"ok": True}


@app.post("/api/me")
async def my_balance(request: Request):
    data = await request.json()

    telegram_id, row, energy = await get_user(
        data.get("initData")
    )

    return {
        "telegram_id": telegram_id,
        "username": row["username"],
        "first_name": row["first_name"],
        "balance": row["balance"],
        "energy": energy,
        "total_taps": row["total_taps"]
    }


@app.post("/api/tap")
async def tap_coin(request: Request):
    data = await request.json()

    telegram_id, row, energy = await get_user(
        data.get("initData")
    )

    if energy <= 0:
        return {
            "success": False,
            "balance": row["balance"],
            "energy": 0,
            "total_taps": row["total_taps"]
        }

    updated = await pool.fetchrow(
        """
        UPDATE users
        SET balance = balance + 1,
            energy = energy - 1,
            total_taps = total_taps + 1,
            energy_updated_at = NOW()
        WHERE telegram_id = $1
          AND energy > 0
        RETURNING balance, energy, total_taps
        """,
        telegram_id
    )

    if not updated:
        return {
            "success": False,
            "balance": row["balance"],
            "energy": 0,
            "total_taps": row["total_taps"]
        }

    return {
        "success": True,
        "balance": updated["balance"],
        "energy": updated["energy"],
        "total_taps": updated["total_taps"]
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000"))
    )
