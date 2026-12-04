import secrets
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import asyncpg

from portal.config import settings


_pool: asyncpg.Pool | None = None


def make_token() -> str:
    """URL-safe random 32-byte token."""
    return secrets.token_urlsafe(32)


@dataclass
class User:
    id: int
    email: str
    sign_in_token: str
    container_token: str
    is_active: bool


@dataclass
class BetaSignup:
    id: int
    email: str
    message: Optional[str]
    source: Optional[str]
    ip: Optional[str]
    user_agent: Optional[str]
    created_at: object  # datetime, kept loose to avoid importing


def _row_to_user(row: asyncpg.Record) -> User:
    return User(
        id=row["id"],
        email=row["email"],
        sign_in_token=row["sign_in_token"],
        container_token=row["container_token"],
        is_active=row["is_active"],
    )


async def init_pool() -> asyncpg.Pool:
    global _pool
    _pool = await asyncpg.create_pool(settings.database_url, min_size=1, max_size=10)
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("DB pool not initialized")
    return _pool


async def run_migrations() -> None:
    migrations_dir = Path(__file__).parent / "migrations"
    files = sorted(migrations_dir.glob("*.sql"))
    async with get_pool().acquire() as conn:
        for f in files:
            await conn.execute(f.read_text())


async def ping() -> bool:
    async with get_pool().acquire() as conn:
        return (await conn.fetchval("SELECT 1")) == 1


async def create_user(email: str) -> User:
    sign_in_token = make_token()
    container_token = make_token()
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO users (email, sign_in_token, container_token)
            VALUES ($1, $2, $3)
            RETURNING id, email, sign_in_token, container_token, is_active
            """,
            email.strip().lower(),
            sign_in_token,
            container_token,
        )
    return _row_to_user(row)


async def upsert_user_with_container_token(
    email: str, container_token: str
) -> User:
    """Idempotent seed for dev. If the email exists, refreshes its
    container token and reactivates; otherwise creates the row with a
    fresh sign-in token alongside the given container token.
    """
    sign_in_token = make_token()
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO users (email, sign_in_token, container_token, is_active)
            VALUES ($1, $2, $3, TRUE)
            ON CONFLICT (email) DO UPDATE
              SET container_token = EXCLUDED.container_token,
                  is_active = TRUE
            RETURNING id, email, sign_in_token, container_token, is_active
            """,
            email.strip().lower(),
            sign_in_token,
            container_token,
        )
    return _row_to_user(row)


async def get_user_by_id(user_id: int) -> Optional[User]:
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, email, sign_in_token, container_token, is_active "
            "FROM users WHERE id = $1",
            user_id,
        )
    return _row_to_user(row) if row else None


async def get_active_user_by_sign_in_token(token: str) -> Optional[User]:
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, email, sign_in_token, container_token, is_active "
            "FROM users WHERE sign_in_token = $1 AND is_active",
            token,
        )
    return _row_to_user(row) if row else None


async def get_active_user_by_container_token(token: str) -> Optional[User]:
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, email, sign_in_token, container_token, is_active "
            "FROM users WHERE container_token = $1 AND is_active",
            token,
        )
    return _row_to_user(row) if row else None


async def list_users() -> list[User]:
    async with get_pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, email, sign_in_token, container_token, is_active "
            "FROM users ORDER BY id"
        )
    return [_row_to_user(r) for r in rows]


async def request_signin_link(email: str) -> None:
    """Record that the active user with this email asked for a new sign-in link.

    One pending request per user. An unknown or inactive address records nothing,
    and the caller answers the same either way.
    """
    async with get_pool().acquire() as conn:
        await conn.execute(
            "INSERT INTO signin_requests (user_id) "
            "SELECT id FROM users WHERE email = $1 AND is_active "
            "ON CONFLICT (user_id) DO NOTHING",
            email.strip().lower(),
        )


async def list_signin_requests() -> list[tuple[User, object]]:
    """Active users with a pending request, oldest first, with when they asked."""
    async with get_pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT u.id, u.email, u.sign_in_token, u.container_token, u.is_active, r.requested_at "
            "FROM signin_requests r JOIN users u ON u.id = r.user_id WHERE u.is_active "
            "ORDER BY r.requested_at")
    return [(_row_to_user(r), r["requested_at"]) for r in rows]


async def clear_signin_request(user_id: int) -> None:
    async with get_pool().acquire() as conn:
        await conn.execute("DELETE FROM signin_requests WHERE user_id = $1", user_id)


async def deactivate_user(user_id: int) -> None:
    async with get_pool().acquire() as conn:
        await conn.execute("UPDATE users SET is_active = FALSE WHERE id = $1", user_id)


async def regenerate_sign_in_token(user_id: int) -> str:
    new_token = make_token()
    async with get_pool().acquire() as conn:
        await conn.execute(
            "UPDATE users SET sign_in_token = $1 WHERE id = $2", new_token, user_id
        )
    return new_token


async def regenerate_container_token(user_id: int) -> str:
    new_token = make_token()
    async with get_pool().acquire() as conn:
        await conn.execute(
            "UPDATE users SET container_token = $1 WHERE id = $2", new_token, user_id
        )
    return new_token


# ---------- Beta signups ----------

def _row_to_beta_signup(row: asyncpg.Record) -> BetaSignup:
    return BetaSignup(
        id=row["id"],
        email=row["email"],
        message=row["message"],
        source=row["source"],
        ip=row["ip"],
        user_agent=row["user_agent"],
        created_at=row["created_at"],
    )


async def create_beta_signup(
    email: str,
    message: Optional[str] = None,
    source: Optional[str] = None,
    ip: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> tuple[BetaSignup, bool]:
    """Insert a beta signup. Returns (row, created) where `created` is False
    if the email was already on the list (idempotent)."""
    normalized = email.strip().lower()
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO beta_signups (email, message, source, ip, user_agent)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (LOWER(email)) DO NOTHING
            RETURNING id, email, message, source, ip, user_agent, created_at
            """,
            normalized, message, source, ip, user_agent,
        )
        if row is not None:
            return _row_to_beta_signup(row), True
        existing = await conn.fetchrow(
            """
            SELECT id, email, message, source, ip, user_agent, created_at
            FROM beta_signups WHERE LOWER(email) = $1
            """,
            normalized,
        )
        return _row_to_beta_signup(existing), False


async def list_beta_signups() -> list[BetaSignup]:
    async with get_pool().acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, email, message, source, ip, user_agent, created_at
            FROM beta_signups ORDER BY created_at DESC
            """
        )
    return [_row_to_beta_signup(r) for r in rows]


# ---------- Variant events (#547) ----------

async def create_variant_event(
    variant: str,
    event_type: str,
    ip_hash: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> None:
    async with get_pool().acquire() as conn:
        await conn.execute(
            """
            INSERT INTO variant_events (variant, event_type, ip_hash, user_agent)
            VALUES ($1, $2, $3, $4)
            """,
            variant, event_type, ip_hash, user_agent,
        )


async def variant_event_counts() -> list[tuple[str, str, int]]:
    """Per-variant, per-event-type counts — the test readout query."""
    async with get_pool().acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT variant, event_type, count(*) AS n
            FROM variant_events
            GROUP BY variant, event_type
            ORDER BY variant, event_type
            """
        )
    return [(r["variant"], r["event_type"], r["n"]) for r in rows]


# ---------- Stripe subscriptions ----------

async def upsert_subscription(
    stripe_subscription_id: str,
    stripe_customer_id: Optional[str] = None,
    email: Optional[str] = None,
    price_id: Optional[str] = None,
    status: Optional[str] = None,
    current_period_end: Optional[datetime] = None,
) -> None:
    """Insert or update one subscription row.

    A `None` argument leaves the stored column alone, so the checkout and
    subscription webhook events can arrive in either order.
    """
    async with get_pool().acquire() as conn:
        await conn.execute(
            """
            INSERT INTO subscriptions (
              stripe_subscription_id, stripe_customer_id, email,
              price_id, status, current_period_end
            )
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (stripe_subscription_id) DO UPDATE SET
              stripe_customer_id = COALESCE(EXCLUDED.stripe_customer_id, subscriptions.stripe_customer_id),
              email = COALESCE(EXCLUDED.email, subscriptions.email),
              price_id = COALESCE(EXCLUDED.price_id, subscriptions.price_id),
              status = COALESCE(EXCLUDED.status, subscriptions.status),
              current_period_end = COALESCE(EXCLUDED.current_period_end, subscriptions.current_period_end),
              updated_at = NOW()
            """,
            stripe_subscription_id,
            stripe_customer_id,
            email.strip().lower() if email else None,
            price_id,
            status,
            current_period_end,
        )


async def get_subscription(stripe_subscription_id: str) -> Optional[asyncpg.Record]:
    async with get_pool().acquire() as conn:
        return await conn.fetchrow(
            "SELECT * FROM subscriptions WHERE stripe_subscription_id = $1",
            stripe_subscription_id,
        )
