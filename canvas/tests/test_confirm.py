"""Stage 3: confirming a hold keeps the tile; a lapsed hold can't be kept."""

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Tuple

from httpx import AsyncClient, Response
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.redis_publisher import RedisPublisher
from app.api.deps import get_session
from app.core.database import SessionLocal
from app.main import app
from app.models.claims import HELD, Claim
from app.worker import release_expired
from tests.conftest import Events, auth

CLAIMS = "/api/v1/claims/"


async def hold_a_tile(client: AsyncClient) -> int:
    res = await client.post(
        CLAIMS, json={"x0": 4, "y0": 7, "x1": 5, "y1": 8, "colour": "#ff0055"}
    )
    assert res.status_code == 201, res.json()
    return int(res.json()["id"])


def confirm(claim_id: int) -> str:
    return f"{CLAIMS}{claim_id}/confirm"


async def test_the_owner_confirms_their_hold(client: AsyncClient, events: Events):
    claim_id = await hold_a_tile(client)
    await events.clear()

    res = await client.post(confirm(claim_id))

    assert res.status_code == 200, res.json()
    assert res.json()["status"] == "confirmed"
    assert [e.status for e in await events.published()] == ["confirmed"]


async def test_confirming_twice_is_a_safe_retry(client: AsyncClient, events: Events):
    """A confirm whose response was lost gets retried; the retry must not fail."""
    claim_id = await hold_a_tile(client)
    await client.post(confirm(claim_id))
    await events.clear()

    res = await client.post(confirm(claim_id))

    assert res.status_code == 200
    assert res.json()["status"] == "confirmed"
    assert await events.published() == []


async def test_someone_elses_hold_cannot_be_confirmed(client: AsyncClient):
    claim_id = await hold_a_tile(client)

    res = await client.post(confirm(claim_id), headers=auth(sub="mallory"))

    assert res.status_code == 403
    assert (await client.get(CLAIMS)).json()[0]["status"] == HELD


async def test_a_lapsed_hold_cannot_be_confirmed(
    client: AsyncClient, session: AsyncSession, events: Events
):
    """The deadline decides, not whether the sweep has got round to it yet."""
    claim_id = await hold_a_tile(client)
    claim = await session.get(Claim, claim_id)
    assert claim is not None
    claim.expires_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    await session.commit()
    await events.clear()

    res = await client.post(confirm(claim_id))

    assert res.status_code == 409
    assert await events.published() == []


async def test_a_released_hold_cannot_be_confirmed(
    client: AsyncClient, session: AsyncSession
):
    claim_id = await hold_a_tile(client)
    claim = await session.get(Claim, claim_id)
    assert claim is not None
    claim.status = "released"
    await session.commit()

    res = await client.post(confirm(claim_id))

    assert res.status_code == 409


async def test_an_unknown_claim_is_not_found(client: AsyncClient):
    assert (await client.post(confirm(999_999))).status_code == 404


async def test_confirming_needs_a_token(anonymous: AsyncClient):
    assert (await anonymous.post(confirm(1))).status_code == 401


async def queued_on_a_lock(observer: AsyncSession, pid: int) -> None:
    """Return once Postgres reports backend `pid` waiting on a lock.

    pg_stat_activity is a snapshot per transaction, so each look ends its own.
    """
    deadline = time.monotonic() + 5
    while True:
        waiting = await observer.scalar(
            text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
            {"pid": pid},
        )
        await observer.commit()
        if waiting == "Lock":
            return
        assert time.monotonic() < deadline, f"backend {pid} never queued"


async def race(
    client: AsyncClient, publisher: RedisPublisher, sweep_first: bool
) -> Tuple[Response, str]:
    """Confirm and sweep the same hold at its deadline, in a chosen order.

    Each believes it may act: the confirm's transaction began just before the
    deadline and the sweep's just after (Postgres's now() is fixed when a
    transaction begins). A third session locks the row; each contender starts
    only once Postgres shows the one before it queued, and Postgres hands them
    the row in the order they arrived.
    """
    async with (
        SessionLocal() as locker,
        SessionLocal() as confirming,
        SessionLocal() as sweeping,
        SessionLocal() as observer,
    ):
        before_deadline = await confirming.scalar(select(func.now()))
        assert before_deadline is not None
        deadline = before_deadline + timedelta(milliseconds=1)
        claim = Claim(
            x0=4,
            y0=7,
            x1=5,
            y1=8,
            owner="1",
            colour="#ff0055",
            status=HELD,
            expires_at=deadline,
        )
        locker.add(claim)
        await locker.commit()
        # now() is fixed when a transaction begins: restart the sweep's until
        # it begins after the deadline.
        swept_at = deadline
        while swept_at <= deadline:
            await sweeping.rollback()
            swept_at = await sweeping.scalar(select(func.now())) or deadline

        await locker.scalar(select(Claim).where(Claim.id == claim.id).with_for_update())
        app.dependency_overrides[get_session] = lambda: confirming

        async def do_confirm() -> Response:
            return await client.post(confirm(claim.id))

        async def do_sweep() -> None:
            await release_expired(sweeping, publisher)

        confirm_pid = await confirming.scalar(select(func.pg_backend_pid()))
        sweep_pid = await sweeping.scalar(select(func.pg_backend_pid()))
        assert confirm_pid is not None and sweep_pid is not None
        order = [(do_sweep, sweep_pid), (do_confirm, confirm_pid)]
        if not sweep_first:
            order.reverse()

        contenders = []
        for contend, pid in order:
            contenders.append(asyncio.create_task(contend()))
            await queued_on_a_lock(observer, pid)
        await locker.commit()
        results = await asyncio.gather(*contenders)
        res = next(r for r in results if isinstance(r, Response))

        status = await locker.scalar(select(Claim.status).where(Claim.id == claim.id))
        assert status is not None
        return res, status


async def test_a_sweep_that_gets_the_row_first_wins(
    client: AsyncClient, events: Events, publisher: RedisPublisher
):
    res, status = await race(client, publisher, sweep_first=True)

    assert res.status_code == 409
    assert status == "released"
    assert [e.status for e in await events.published()] == ["released"]


async def test_a_confirm_that_gets_the_row_first_wins(
    client: AsyncClient, events: Events, publisher: RedisPublisher
):
    res, status = await race(client, publisher, sweep_first=False)

    assert res.status_code == 200
    assert status == "confirmed"
    assert [e.status for e in await events.published()] == ["confirmed"]
