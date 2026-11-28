"""The stand-in other services test against must answer as users does.

canvas never sees users in its own suite, only testkit's stand-in. If users
changes what it publishes and the stand-in does not follow, canvas stays green
against a users that no longer exists. This is the test that goes red instead,
here, in seconds, without a cluster.

Key values differ by design -- the stand-in serves whatever key a consumer
tests with -- so what must match is the shape: route, status, content type,
and the members every key carries.
"""

from typing import Dict, Iterator, Tuple

import httpx
import jwt
import pytest
from httpx import AsyncClient
from testkit.stubs.users import JWKS_PATH, UsersStub

from app.core.config import settings


@pytest.fixture()
def stand_in() -> Iterator[UsersStub]:
    stub = UsersStub()
    stub.start()
    yield stub
    stub.stop()


async def test_the_stand_in_publishes_keys_shaped_as_users_does(
    client: AsyncClient, stand_in: UsersStub
):
    real = await client.get(JWKS_PATH)
    async with httpx.AsyncClient() as http:
        stubbed = await http.get(stand_in.jwks_url)

    assert stubbed.status_code == real.status_code == 200
    assert stubbed.headers["content-type"] == real.headers["content-type"]
    assert [sorted(k) for k in stubbed.json()["keys"]] == [
        sorted(k) for k in real.json()["keys"]
    ]


def _shape(token: str) -> Tuple[Dict[str, type], Dict[str, type]]:
    """Each header field and claim, mapped to the type of its value."""
    header = jwt.get_unverified_header(token)
    claims = jwt.decode(token, options={"verify_signature": False})
    return (
        {name: type(value) for name, value in header.items()},
        {name: type(value) for name, value in claims.items()},
    )


async def test_the_stand_in_mints_tokens_shaped_as_users_issues_them(
    client: AsyncClient, stand_in: UsersStub
):
    """What canvas is tested with must be what canvas is sent: a real login for
    canvas, against the stand-in's default token.
    """
    res = await client.post(
        "/api/v1/login/",
        data={
            "username": settings.FIRST_USER_EMAIL,
            "password": settings.FIRST_USER_PASSWORD.get_secret_value(),
            "audience": "canvas",
        },
    )
    assert res.status_code == 200, res.json()

    assert _shape(stand_in.mint()) == _shape(res.json()["access_token"])
