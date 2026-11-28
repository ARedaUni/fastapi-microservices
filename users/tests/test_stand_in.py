"""The stand-in other services test against must answer as users does.

canvas never sees users in its own suite, only testkit's stand-in. If users
changes what it publishes and the stand-in does not follow, canvas stays green
against a users that no longer exists. This is the test that goes red instead,
here, in seconds, without a cluster.

Key values differ by design -- the stand-in serves whatever key a consumer
tests with -- so what must match is the shape: route, status, content type,
and the members every key carries.
"""

from typing import Iterator

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import AsyncClient
from testkit.stubs.users import JWKS_PATH, UsersStub


@pytest.fixture()
def stand_in() -> Iterator[UsersStub]:
    stub = UsersStub()
    stub.publish(
        rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key(),
        kid="any-consumer-key",
    )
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
