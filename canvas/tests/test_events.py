import asyncio
from datetime import datetime, timezone
from typing import AsyncIterator

import httpx
import pytest
import redis.asyncio as redis

from app.adapters.redis_publisher import RedisPublisher, create_client
from app.schemas.claim import ClaimRead

STREAM = "/api/v1/claims/stream"


def an_event() -> ClaimRead:
    return ClaimRead(
        id=1,
        x0=1,
        y0=1,
        x1=2,
        y1=2,
        owner="ada",
        colour="#ff0000",
        status="held",
        expires_at=datetime.now(timezone.utc),
    )


async def publish_until_cancelled(publisher: RedisPublisher, event: ClaimRead) -> None:
    # The stream subscribes only after its headers are sent, a real round trip
    # to Redis, so the first publish can race ahead of it. Retry, don't guess.
    while True:
        await publisher.publish_claim_event(event)
        await asyncio.sleep(0.05)


async def test_the_stream_relays_a_redis_event_as_one_sse_frame(
    live_server: str, publisher: RedisPublisher
):
    event = an_event()
    async with (
        httpx.AsyncClient(base_url=live_server) as http,
        http.stream("GET", STREAM) as res,
    ):
        assert res.headers["content-type"].startswith("text/event-stream")
        lines = res.aiter_lines()
        publishing = asyncio.create_task(publish_until_cancelled(publisher, event))
        try:
            data = await asyncio.wait_for(anext(lines), timeout=3)
            end_of_frame = await asyncio.wait_for(anext(lines), timeout=3)
        finally:
            publishing.cancel()

    assert data == f"data: {event.model_dump_json()}"
    assert end_of_frame == ""


async def test_the_stream_needs_no_token(live_server: str):
    """Same rule as list_claims: the canvas is the public artefact."""
    async with (
        httpx.AsyncClient(base_url=live_server) as http,
        http.stream("GET", STREAM) as res,
    ):
        assert res.status_code == 200


@pytest.fixture()
async def redis_client() -> AsyncIterator["redis.Redis"]:
    client = create_client()  # real REDIS_HOST/PORT from the env
    yield client
    await client.aclose()


async def test_redis_publisher_delivers_to_a_real_subscriber(
    redis_client: "redis.Redis",
):
    """The adapter on its own: what goes in at publish comes out at subscribe."""
    publisher = RedisPublisher(redis_client, channel="canvas-test:claims")
    event = ClaimRead(
        id=1,
        x0=1,
        y0=1,
        x1=2,
        y1=2,
        owner="ada",
        colour="#ff0000",
        status="held",
        expires_at=datetime.now(timezone.utc),
    )
    messages = publisher.subscribe()

    async def publish_until_seen() -> None:
        # subscribe() only registers with Redis once it is first iterated, and
        # that SUBSCRIBE is a real network round trip -- so the first publish
        # can legitimately race ahead of it. Retry rather than guess a sleep.
        for _ in range(50):
            await publisher.publish_claim_event(event)
            await asyncio.sleep(0.05)

    publishing = asyncio.create_task(publish_until_seen())
    try:
        received = await asyncio.wait_for(messages.__anext__(), timeout=3)
    finally:
        publishing.cancel()
        await messages.aclose()

    assert received == event.model_dump_json()
