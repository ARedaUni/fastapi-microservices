"""What canvas' tests need: Postgres, Redis, and users on the network.

Loaded with `-p tests.containers` (see pyproject.toml), so it runs before
conftest.py imports `app`. testkit does the starting; this only declares.
"""

from pathlib import Path

import pytest
from testkit import containers
from testkit.stubs.users import users


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> None:
    users.start()
    containers.start(
        early_config,
        service="canvas",
        root=Path(__file__).resolve().parent.parent,
        stores=["postgres", "redis"],
        env={
            "PROJECT_NAME": "canvas-integration",
            "JWT_ISSUER": "http://users.test",
            "JWKS_URL": users.jwks_url,
        },
    )


def pytest_unconfigure() -> None:
    containers.stop()
