"""What users' tests need: Postgres, a signing key, and the first superuser.

Loaded with `-p tests.containers` (see pyproject.toml), so it runs before
conftest.py imports `app`. testkit does the starting; this only declares.
"""

import base64
import secrets
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from testkit import containers


def _signing_key() -> str:
    """A key made for this run alone, so no private key is ever committed.

    Base64 of a PEM, the form config validates at import.
    """
    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return base64.b64encode(pem).decode()


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> None:
    containers.start(
        early_config,
        service="users",
        root=Path(__file__).resolve().parent.parent,
        stores=["postgres"],
        env={
            "PROJECT_NAME": "users-integration",
            "JWT_ISSUER": "http://users.test",
            "ACCESS_TOKEN_EXPIRE_MINUTES": "10",
            "JWT_PRIVATE_KEY": _signing_key(),
            "FIRST_USER_EMAIL": "admin@example.com",
            "FIRST_USER_PASSWORD": secrets.token_hex(16),
        },
        setup=[
            ["-m", "alembic", "upgrade", "head"],
            ["-m", "scripts.initial_data"],  # the seed production's prestart runs
        ],
    )


def pytest_unconfigure() -> None:
    containers.stop()
