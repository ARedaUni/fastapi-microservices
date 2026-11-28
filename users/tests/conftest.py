from typing import Dict, Iterator

import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models.users import User


@pytest.fixture(autouse=True)
async def only_the_first_superuser() -> None:
    """Each test meets the database the seed leaves: one superuser, no one else.

    Every test reaches Postgres through the app's own sessions, so what a test
    commits is really committed, and cleared here before the next one.
    """
    async with SessionLocal() as session:
        await session.execute(
            delete(User).where(User.email != settings.FIRST_USER_EMAIL)
        )
        await session.commit()


@pytest.fixture(autouse=True)
def no_leftover_overrides() -> Iterator[None]:
    yield
    app.dependency_overrides.clear()


@pytest.fixture()
async def client():
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as ac,
        LifespanManager(app),
    ):
        yield ac


@pytest.fixture()
async def superuser_token_headers(client: AsyncClient) -> Dict[str, str]:
    login_data = {
        "username": settings.FIRST_USER_EMAIL,
        "password": settings.FIRST_USER_PASSWORD.get_secret_value(),
    }
    res = await client.post("/api/v1/login/", data=login_data)
    access_token = res.json()["access_token"]
    return {"Authorization": f"Bearer {access_token}"}


@pytest.fixture()
async def normal_user(
    client: AsyncClient, superuser_token_headers: Dict[str, str]
) -> Dict[str, str]:
    """A non-superuser, created through the API so the password hash is real."""
    credentials = {"email": "normal@example.com", "password": "normal-password"}
    res = await client.post(
        "/api/v1/users/", json=credentials, headers=superuser_token_headers
    )
    assert res.status_code == 200, res.json()
    return {**credentials, "id": res.json()["id"]}


@pytest.fixture()
async def normal_user_token_headers(
    client: AsyncClient, normal_user: Dict[str, str]
) -> Dict[str, str]:
    res = await client.post(
        "/api/v1/login/",
        data={"username": normal_user["email"], "password": normal_user["password"]},
    )
    assert res.status_code == 200, res.json()
    return {"Authorization": f"Bearer {res.json()['access_token']}"}
