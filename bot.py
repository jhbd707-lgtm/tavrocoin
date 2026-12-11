
import os
import json
import hmac
import hashlib
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import parse_qsl
from contextlib import asynccontextmanager

import asyncpg
import httpx
from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware


BOT_TOKEN = os.getenv("BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")

BOT_USERNAME = "tavrocoin_bot"
WEB_APP_URL = "https://jhbd707-lgtm.github.io/tavrocoin/"
WEBHOOK_PATH = "/telegram-webhook"

DAILY_LIMIT = 500
REFERRAL_BONUS = 100
BISHKEK = ZoneInfo("Asia/Bishkek")

pool = None


def current_cycle():
    # Kunlik limit har kuni 03:00 da yangilanadi.
    return (datetime.now(BISHKEK) - timedelta(hours=3)).date()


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
    cycle = current_cycle()

    # Yangi foydalanuvchini joriy kunlik sikl bilan qo'shamiz.
    await pool.execute(
        """
        INSERT INTO users (
            telegram_id, username, first_name, daily_cycle
        )
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (telegram_id)
        DO UPDATE SET
            username = EXCLUDED.username,
            first_name = EXCLUDED.first_name
        """,
        telegram_id,
        user.get("username"),
        user.get("first_name", ""),
        cycle
    )

    # Yangi kun boshlangan bo'lsa, limitni tiklaymiz.
    await pool.execute(
        """
        UPDATE users
        SET daily_earned = 0,
            daily_cycle = $1
        WHERE telegram_id = $2
          AND daily_cycle IS DISTINCT FROM $1
        """,
        cycle,
        telegram_id
    )

    row = await pool.fetchrow(
        "SELECT * FROM users WHERE telegram_id = $1",
        telegram_id
    )

    # Har 3 soniyada 1 energiya tiklanadi.
    elapsed = int(
        (time.time() - row["energy_updated_at"].timestamp()) / 3
    )

    if elapsed > 0:
        energy = min(1000, row["energy"] + elapsed)

        await pool.execute(
            """
            UPDATE users
            SET energy = $1,
                energy_updated_at =
                    energy_updated_at + ($2 * INTERVAL '3 seconds')
            WHERE telegram_id = $3
            """,
            energy,
            elapsed,
            telegram_id
        )

    row = await pool.fetchrow(
        "SELECT * FROM users WHERE telegram_id = $1",
        telegram_id
    )

    return telegram_id, row, cycle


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

    # Asosiy foydalanuvchilar jadvali.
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

    # Kunlik limit ustunlari.
    await pool.execute("""
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS daily_earned INTEGER NOT NULL DEFAULT 0
    """)

    await pool.execute("""
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS daily_cycle DATE
    """)

    # Eski foydalanuvchilarning bo'sh sikl qiymatini to'ldiramiz.
    await pool.execute("""
        UPDATE users
        SET daily_cycle = $1
        WHERE daily_cycle IS NULL
    """, current_cycle())

    await pool.execute("""
        ALTER TABLE users
        ALTER COLUMN daily_cycle SET DEFAULT CURRENT_DATE
    """)

    await pool.execute("""
        ALTER TABLE users
        ALTER COLUMN daily_cycle SET NOT NULL
    """)

    # Referral jadvali.
    await pool.execute("""
        CREATE TABLE IF NOT EXISTS referrals (
            id BIGSERIAL PRIMARY KEY,
            inviter_id BIGINT NOT NULL REFERENCES users(telegram_id),
            invitee_id BIGINT NOT NULL UNIQUE REFERENCES users(telegram_id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)

    # Telegram webhook.
    if RENDER_URL:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/setWebhook",
                json={
                    "url": f"{RENDER_URL}{WEBHOOK_PATH}",
                    "drop_pending_updates": True
                }
            )
            response.raise_for_status()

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


async def register_referral(new_user_id, inviter_id):
    if new_user_id == inviter_id:
        return False

    async with pool.acquire() as connection:
        async with connection.transaction():

            inviter = await connection.fetchrow(
                "SELECT telegram_id FROM users WHERE telegram_id = $1",
                inviter_id
            )

            if not inviter:
                return False

            referral = await connection.fetchrow(
                """
                INSERT INTO referrals (inviter_id, invitee_id)
                VALUES ($1, $2)
                ON CONFLICT (invitee_id) DO NOTHING
                RETURNING id
                """,
                inviter_id,
                new_user_id
            )

            if not referral:
                return False

            await connection.execute(
                """
                UPDATE users
                SET balance = balance + $1
                WHERE telegram_id = $2
                """,
                REFERRAL_BONUS,
                inviter_id
            )

            return True


@app.post(WEBHOOK_PATH)
async def telegram_webhook(request: Request):
    update = await request.json()
    message = update.get("message", {})

    text = message.get("text", "")
    chat_id = message.get("chat", {}).get("id")
    telegram_user = message.get("from", {})

    if not chat_id:
        return {"ok": True}

    keyboard = None

    if text.startswith("/start"):
        parts = text.split(maxsplit=1)
        start_argument = parts[1] if len(parts) > 1 else ""

        new_user_id = telegram_user.get("id")
        username = telegram_user.get("username")
        first_name = telegram_user.get("first_name", "")

        if new_user_id:
            inserted = await pool.fetchrow(
                """
                INSERT INTO users (
                    telegram_id, username, first_name, daily_cycle
                )
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (telegram_id) DO NOTHING
                RETURNING telegram_id
                """,
                new_user_id,
                username,
                first_name,
                current_cycle()
            )

            if not inserted:
                await pool.execute(
                    """
                    UPDATE users
                    SET username = $1,
                        first_name = $2
                    WHERE telegram_id = $3
                    """,
                    username,
                    first_name,
                    new_user_id
                )

            elif start_argument.startswith("ref_"):
                try:
                    inviter_id = int(start_argument[4:])

                    await register_referral(
                        int(new_user_id),
                        inviter_id
                    )
                except ValueError:
                    pass

        reply = (
            "Добро пожаловать в TAVRO COIN! 🪙\n\n"
            "Собирайте монеты и приглашайте друзей!\n\n"
            "Ежедневный лимит: 500 монет.\n"
            "Новый лимит каждый день в 03:00."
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

    telegram_id, row, cycle = await get_user(
        data.get("initData")
    )

    referrals_count = await pool.fetchval(
        """
        SELECT COUNT(*)
        FROM referrals
        WHERE inviter_id = $1
        """,
        telegram_id
    )

    return {
        "telegram_id": telegram_id,
        "username": row["username"],
        "first_name": row["first_name"],
        "balance": row["balance"],
        "energy": row["energy"],
        "total_taps": row["total_taps"],
        "daily_earned": row["daily_earned"],
        "daily_limit": DAILY_LIMIT,
        "daily_remaining": max(
            0, DAILY_LIMIT - row["daily_earned"]
        ),
        "referrals_count": referrals_count,
        "referral_link": (
            f"https://t.me/{BOT_USERNAME}?start=ref_{telegram_id}"
        )
    }


@app.post("/api/tap")
async def tap_coin(request: Request):
    data = await request.json()

    telegram_id, row, cycle = await get_user(
        data.get("initData")
    )

    if row["daily_earned"] >= DAILY_LIMIT:
        return {
            "success": False,
            "reason": "daily_limit",
            "balance": row["balance"],
            "energy": row["energy"],
            "total_taps": row["total_taps"],
            "daily_earned": row["daily_earned"],
            "daily_limit": DAILY_LIMIT,
            "daily_remaining": 0
        }

    if row["energy"] <= 0:
        return {
            "success": False,
            "reason": "energy",
            "balance": row["balance"],
            "energy": 0,
            "total_taps": row["total_taps"],
            "daily_earned": row["daily_earned"],
            "daily_limit": DAILY_LIMIT,
            "daily_remaining": DAILY_LIMIT - row["daily_earned"]
        }

    updated = await pool.fetchrow(
        """
        UPDATE users
        SET balance = balance + 1,
            energy = energy - 1,
            total_taps = total_taps + 1,
            daily_earned = daily_earned + 1,
            energy_updated_at = NOW()
        WHERE telegram_id = $1
          AND energy > 0
          AND daily_cycle = $2
          AND daily_earned < $3
        RETURNING balance, energy, total_taps, daily_earned
        """,
        telegram_id,
        cycle,
        DAILY_LIMIT
    )

    if not updated:
        latest = await pool.fetchrow(
            "SELECT * FROM users WHERE telegram_id = $1",
            telegram_id
        )

        reason = (
            "daily_limit"
            if latest["daily_earned"] >= DAILY_LIMIT
            else "energy"
        )

        return {
            "success": False,
            "reason": reason,
            "balance": latest["balance"],
            "energy": latest["energy"],
            "total_taps": latest["total_taps"],
            "daily_earned": latest["daily_earned"],
            "daily_limit": DAILY_LIMIT,
            "daily_remaining": max(
                0, DAILY_LIMIT - latest["daily_earned"]
            )
        }

    return {
        "success": True,
        "balance": updated["balance"],
        "energy": updated["energy"],
        "total_taps": updated["total_taps"],
        "daily_earned": updated["daily_earned"],
        "daily_limit": DAILY_LIMIT,
        "daily_remaining": max(
            0, DAILY_LIMIT - updated["daily_earned"]
        )
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000"))
    )
