import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Dict, Iterator, List
from uuid import uuid4

import jwt
import pytest
import uvicorn
from asgi_lifespan import LifespanManager
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import ASGITransport, AsyncClient
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.redis_publisher import CLAIMS_CHANNEL, RedisPublisher, create_client
from app.core import security
from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models.claims import Claim
from app.schemas.claim import ClaimRead
from tests.users_stub import users

# A key users never signed anything with, standing in for the one it did.
# canvas cannot tell the difference, which is the property being relied on.
SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "test-signing-key"
JWKS = {
    "keys": [
        {
            **RSAAlgorithm.to_jwk(SIGNING_KEY.public_key(), as_dict=True),
            "kid": KID,
            "use": "sig",
            "alg": "RS256",
        }
    ]
}


def mint(
    *,
    sub: str = "1",
    key: Any = SIGNING_KEY,
    kid: str = KID,
    aud: Any = None,
    iss: str = "",
    expires_in: timedelta = timedelta(minutes=10),
) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "iss": iss or settings.JWT_ISSUER,
            "sub": sub,
            "aud": aud or ["users", "canvas"],
            "iat": now,
            "exp": now + expires_in,
        },
        key=key,
        algorithm="RS256",
        headers={"kid": kid},
    )


def auth(**kwargs: Any) -> Dict[str, str]:
    return {"Authorization": f"Bearer {mint(**kwargs)}"}


@pytest.fixture(autouse=True)
def published_keys() -> None:
    """users publishes this run's key, and canvas starts every test knowing nothing.

    The key-set cache and the absent-kid memory are both process-global, so one
    test's fetch or forgery would otherwise decide the next test's answer.
    """
    users.jwks = JWKS
    users.requests = 0
    if security.jwks_client.jwk_set_cache is not None:
        security.jwks_client.jwk_set_cache.jwk_set_with_timestamp = None
    security._unknown_kids.clear()


@pytest.fixture(autouse=True)
async def blank_canvas() -> None:
    """Every test starts on an empty grid.

    Requests use canvas' own sessions and really commit, so the reset is a
    delete, not a rollback. No other worker can see this database.
    """
    async with SessionLocal() as s:
        await s.execute(delete(Claim))
        await s.commit()


@pytest.fixture(autouse=True)
def no_leftover_overrides() -> Iterator[None]:
    yield
    app.dependency_overrides.clear()


@pytest.fixture()
async def session() -> AsyncIterator[AsyncSession]:
    """The test's own connection, for setting rows up and reading them back."""
    async with SessionLocal() as s:
        yield s


class Events:
    """What a live tab would have heard on `canvas:claims`, read off real Redis.

    published() puts a marker on the channel and reads up to it. Redis delivers
    one channel's messages in the order it received them, so everything canvas
    published before the marker has arrived by then -- which is what makes
    "nothing was published" a firm answer instead of a timeout.
    """

    def __init__(self) -> None:
        self._client = create_client()
        self._pubsub = self._client.pubsub()

    async def listen(self) -> None:
        await self._pubsub.subscribe(CLAIMS_CHANNEL)
        while (await self._pubsub.get_message(timeout=1)) is None:
            pass  # until Redis confirms the subscription

    async def published(self) -> List[ClaimRead]:
        marker = f"marker-{uuid4()}"
        await self._client.publish(CLAIMS_CHANNEL, marker)
        heard: List[ClaimRead] = []
        deadline = asyncio.get_running_loop().time() + 3
        while asyncio.get_running_loop().time() < deadline:
            message = await self._pubsub.get_message(
                ignore_subscribe_messages=True, timeout=1
            )
            if message is None:
                continue
            if message["data"] == marker:
                return heard
            heard.append(ClaimRead.model_validate_json(message["data"]))
        raise AssertionError("the marker never came back from Redis")

    async def clear(self) -> None:
        await self.published()

    async def close(self) -> None:
        await self._pubsub.aclose()
        await self._client.aclose()


@pytest.fixture()
async def events() -> AsyncIterator[Events]:
    heard = Events()
    await heard.listen()
    yield heard
    await heard.close()


@pytest.fixture()
async def publisher() -> AsyncIterator[RedisPublisher]:
    """The real adapter, for code a test calls directly rather than over HTTP."""
    real = RedisPublisher(create_client())
    yield real
    await real.aclose()


@pytest.fixture()
def live_server() -> Iterator[str]:
    """canvas behind a real HTTP server, for a response that never finishes.

    ASGITransport hands back a response only once the app has sent all of it,
    and an SSE stream never has. uvicorn on its own thread streams it as a
    browser would see it.
    """
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=0,
            log_level="warning",
            timeout_graceful_shutdown=1,
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture()
async def client():
    """Authenticated by default -- every claim route now requires a token."""
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test", headers=auth()) as ac,
        LifespanManager(app),
    ):
        yield ac


@pytest.fixture()
async def anonymous():
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as ac,
        LifespanManager(app),
    ):
        yield ac
