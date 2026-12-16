import asyncio
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

import grpc
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from common import db, health, tokens
from common.gen import account_pb2, account_pb2_grpc

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.account")
hasher = PasswordHasher()
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SOLO_DIFFICULTIES = ("easy", "medium", "hard", "impossible")
MAX_DISPLAY_NAME = 16


def _user_id_from_access(raw: str):
    if not raw:
        return None
    try:
        return uuid.UUID(str(tokens.decode_access(raw).get("sub", "")))
    except Exception:
        return None


async def _ensure_ratings(conn, user_id) -> None:
    await conn.execute(
        """
        INSERT INTO ratings (user_id, mode, rating, wins, losses)
        VALUES ($1, 'duel', 1000, 0, 0)
        ON CONFLICT (user_id, mode, difficulty) DO NOTHING
        """,
        user_id,
    )
    await conn.execute(
        """
        INSERT INTO ratings (user_id, mode, difficulty, rating, wins, losses)
        SELECT $1, 'solo', difficulty, 1000, 0, 0
        FROM unnest($2::text[]) AS difficulty
        ON CONFLICT (user_id, mode, difficulty) DO NOTHING
        """,
        user_id,
        list(SOLO_DIFFICULTIES),
    )


def _pair(user, access: str, refresh: str) -> account_pb2.TokenPair:
    return account_pb2.TokenPair(
        access_token=access,
        refresh_token=refresh,
        user_id=str(user["id"]),
        kind=user["kind"],
        display_name=user["display_name"],
    )


class AccountService(account_pb2_grpc.AccountServicer):
    async def _issue(self, conn, user) -> account_pb2.TokenPair:
        refresh = tokens.new_refresh()
        expires = datetime.now(timezone.utc) + timedelta(seconds=tokens.refresh_ttl(user["kind"]))
        await conn.execute(
            "INSERT INTO refresh_tokens (user_id, token_hash, expires_at) VALUES ($1, $2, $3)",
            user["id"],
            tokens.hash_refresh(refresh),
            expires,
        )
        access = tokens.access_token(str(user["id"]), user["kind"], user["display_name"])
        return _pair(user, access, refresh)

    async def _guest_to_upgrade(self, conn, request):
        user_id = None
        if request.refresh_token:
            row = await self._valid_refresh(conn, request.refresh_token)
            now = datetime.now(timezone.utc)
            if row is not None and row["revoked_at"] is None and row["expires_at"] >= now:
                user_id = row["id"]
        if user_id is None:
            user_id = _user_id_from_access(request.access_token)
        if user_id is None:
            return None
        current = await conn.fetchrow("SELECT id, kind FROM users WHERE id = $1", user_id)
        if current is None or current["kind"] != "guest":
            return None
        locked = await conn.fetchrow(
            "SELECT id, kind, display_name FROM users WHERE id = $1 FOR UPDATE",
            current["id"],
        )
        if locked is None or locked["kind"] != "guest":
            return None
        return locked

    async def Register(self, request, context):
        email = request.email.strip().lower()
        name = " ".join(request.display_name.split())
        if not EMAIL.match(email):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Enter a valid email.")
        if len(request.password) < 8:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Password must be at least 8 characters.")
        if not name or len(name) > MAX_DISPLAY_NAME:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                f"Display name must be 1 to {MAX_DISPLAY_NAME} characters.",
            )
        password_hash = hasher.hash(request.password)
        pool = db.pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                guest = await self._guest_to_upgrade(conn, request)
                exists = await conn.fetchval("SELECT 1 FROM users WHERE email = $1", email)
                if exists:
                    await context.abort(grpc.StatusCode.ALREADY_EXISTS, "An account with that email already exists.")
                if guest is not None:
                    user = await conn.fetchrow(
                        """
                        UPDATE users
                        SET kind = 'account', email = $2, password_hash = $3, display_name = $4
                        WHERE id = $1 AND kind = 'guest'
                        RETURNING id, kind, display_name
                        """,
                        guest["id"],
                        email,
                        password_hash,
                        name,
                    )
                    if user is None:
                        await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "That guest session is no longer available.")
                    await conn.execute(
                        """
                        UPDATE refresh_tokens
                        SET revoked_at = now()
                        WHERE user_id = $1 AND revoked_at IS NULL
                        """,
                        user["id"],
                    )
                else:
                    user = await conn.fetchrow(
                        """
                        INSERT INTO users (kind, email, password_hash, display_name)
                        VALUES ('account', $1, $2, $3)
                        RETURNING id, kind, display_name
                        """,
                        email,
                        password_hash,
                        name,
                    )
                await _ensure_ratings(conn, user["id"])
                pair = await self._issue(conn, user)
        if guest is not None:
            log.info("upgraded guest %s", pair.user_id)
        else:
            log.info("registered %s", pair.user_id)
        return pair

    async def Login(self, request, context):
        email = request.email.strip().lower()
        pool = db.pool()
        async with pool.acquire() as conn:
            user = await conn.fetchrow(
                "SELECT id, kind, display_name, password_hash FROM users WHERE email = $1 AND kind = 'account'",
                email,
            )
            if user is None:
                await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid email or password.")
            try:
                hasher.verify(user["password_hash"], request.password)
            except VerifyMismatchError:
                await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid email or password.")
            pair = await self._issue(conn, user)
        return pair

    async def IssueGuest(self, request, context):
        name = "Guest-" + uuid.uuid4().hex[:4]
        pool = db.pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                user = await conn.fetchrow(
                    """
                    INSERT INTO users (kind, display_name)
                    VALUES ('guest', $1)
                    RETURNING id, kind, display_name
                    """,
                    name,
                )
                await _ensure_ratings(conn, user["id"])
                pair = await self._issue(conn, user)
        log.info("guest %s", pair.user_id)
        return pair

    async def _valid_refresh(self, conn, raw: str):
        if not raw:
            return None
        return await conn.fetchrow(
            """
            SELECT r.id AS token_id, r.expires_at, r.revoked_at, u.id, u.kind, u.display_name
            FROM refresh_tokens r
            JOIN users u ON u.id = r.user_id
            WHERE r.token_hash = $1
            """,
            tokens.hash_refresh(raw),
        )

    async def Refresh(self, request, context):
        pool = db.pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await self._valid_refresh(conn, request.refresh_token)
                now = datetime.now(timezone.utc)
                if row is None or row["revoked_at"] is not None or row["expires_at"] < now:
                    await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Refresh token is not valid.")
                await conn.execute("UPDATE refresh_tokens SET revoked_at = now() WHERE id = $1", row["token_id"])
                pair = await self._issue(conn, row)
        return pair

    async def Logout(self, request, context):
        if request.refresh_token:
            pool = db.pool()
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE refresh_tokens SET revoked_at = now() WHERE token_hash = $1 AND revoked_at IS NULL",
                    tokens.hash_refresh(request.refresh_token),
                )
        return account_pb2.Empty()

    async def AddViolation(self, request, context):
        try:
            user_id = uuid.UUID(request.user_id)
            round_id = uuid.UUID(request.round_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if request.reason != "nsfw":
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown violation reason.")
        pool = db.pool()
        async with pool.acquire() as conn:
            owner = await conn.fetchval("SELECT 1 FROM users WHERE id = $1", user_id)
            if not owner:
                await context.abort(grpc.StatusCode.NOT_FOUND, "User not found.")
            await conn.execute(
                """
                INSERT INTO violations (user_id, round_id, reason) VALUES ($1, $2, $3)
                ON CONFLICT (user_id, round_id, reason) DO NOTHING
                """,
                user_id,
                round_id,
                request.reason,
            )
        log.info("violation %s %s", user_id, request.reason)
        return account_pb2.Empty()

    async def GetUser(self, request, context):
        try:
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        pool = db.pool()
        async with pool.acquire() as conn:
            user = await conn.fetchrow(
                "SELECT id, kind, display_name, email FROM users WHERE id = $1",
                user_id,
            )
            if user is None:
                await context.abort(grpc.StatusCode.NOT_FOUND, "User not found.")
            rating = await conn.fetchrow(
                """
                SELECT rating, wins, losses FROM ratings
                WHERE user_id = $1 AND mode = 'duel' AND difficulty IS NULL
                """,
                user_id,
            )
            if rating is None:
                rating = await conn.fetchrow(
                    """
                    INSERT INTO ratings (user_id, mode, rating, wins, losses)
                    VALUES ($1, 'duel', 1000, 0, 0)
                    ON CONFLICT (user_id, mode, difficulty) DO UPDATE
                    SET rating = ratings.rating
                    RETURNING rating, wins, losses
                    """,
                    user_id,
                )
            solo = await conn.fetch(
                """
                SELECT difficulty, wins, losses FROM ratings
                WHERE user_id = $1 AND mode = 'solo'
                ORDER BY CASE difficulty
                    WHEN 'easy' THEN 1
                    WHEN 'medium' THEN 2
                    WHEN 'hard' THEN 3
                    WHEN 'impossible' THEN 4
                    ELSE 5
                END
                """,
                user_id,
            )
            missing = [name for name in SOLO_DIFFICULTIES if name not in {row["difficulty"] for row in solo}]
            if missing:
                await conn.execute(
                    """
                    INSERT INTO ratings (user_id, mode, difficulty, rating, wins, losses)
                    SELECT $1, 'solo', difficulty, 1000, 0, 0
                    FROM unnest($2::text[]) AS difficulty
                    ON CONFLICT (user_id, mode, difficulty) DO NOTHING
                    """,
                    user_id,
                    missing,
                )
                solo = await conn.fetch(
                    """
                    SELECT difficulty, wins, losses FROM ratings
                    WHERE user_id = $1 AND mode = 'solo'
                    ORDER BY CASE difficulty
                        WHEN 'easy' THEN 1
                        WHEN 'medium' THEN 2
                        WHEN 'hard' THEN 3
                        WHEN 'impossible' THEN 4
                        ELSE 5
                    END
                    """,
                    user_id,
                )
        return account_pb2.User(
            user_id=str(user["id"]),
            kind=user["kind"],
            display_name=user["display_name"],
            email=user["email"] or "",
            duel=account_pb2.DuelRecord(
                rating=rating["rating"],
                wins=rating["wins"],
                losses=rating["losses"],
            ),
            solo=[
                account_pb2.SoloRecord(difficulty=row["difficulty"], wins=row["wins"], losses=row["losses"])
                for row in solo
            ],
        )


async def main() -> None:
    await db.init_pool()
    asyncio.create_task(health.beat("account", health.database(db.pool)))
    server = grpc.aio.server()
    account_pb2_grpc.add_AccountServicer_to_server(AccountService(), server)
    # Dual stack, since Railway's private network is IPv6.
    port = "[::]:50051"
    server.add_insecure_port(port)
    await server.start()
    log.info("account listening on %s", port)
    await server.wait_for_termination()


if __name__ == "__main__":
    asyncio.run(main())
