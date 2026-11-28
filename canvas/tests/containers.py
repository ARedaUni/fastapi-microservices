"""Gives each pytest worker its own Postgres and Redis, before `app` is imported.

Loaded with `-p tests.containers` (see pyproject.toml), so it runs ahead of
conftest.py. That ordering is the point: `settings`, `jwks_client` and the
worker's `_redis` are all read once, at import, so the environment has to be
right before anything under `app` loads.

The images match k8s/, so the tests run against the versions production runs.
"""

import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

import pytest
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

from tests.users_stub import users

POSTGRES_IMAGE = "postgres:12"  # k8s/postgres.yaml
REDIS_IMAGE = "redis:alpine"  # k8s/redis.yaml
CANVAS = Path(__file__).resolve().parent.parent

# Settings canvas reads that no container decides.
FIXED_ENV = {
    "PROJECT_NAME": "canvas-integration",
    "JWT_ISSUER": "http://users.test",
}

_started: List[Any] = []


def redis_container() -> RedisContainer:
    """This worker's Redis, for a test that needs it to stop answering."""
    return next(c for c in _started if isinstance(c, RedisContainer))


def worker_id() -> str:
    return os.environ.get("PYTEST_XDIST_WORKER", "main")


def registry_dir() -> Path:
    """Shared by every worker in one run, so a test can see all their addresses."""
    run = os.environ.get("PYTEST_XDIST_TESTRUNUID", f"pid{os.getppid()}")
    path = Path(tempfile.gettempdir()) / f"canvas-integration-{run}"
    path.mkdir(exist_ok=True)
    return path


def registry_entry() -> Dict[str, str]:
    return json.loads((registry_dir() / f"{worker_id()}.json").read_text())


def _is_xdist_controller(early_config: pytest.Config) -> bool:
    # The controller only hands tests to workers. It imports conftest.py, so the
    # settings must parse, but it never opens a connection.
    workers = getattr(early_config.known_args_namespace, "numprocesses", None)
    return bool(workers) and "PYTEST_XDIST_WORKER" not in os.environ


def _start_postgres() -> PostgresContainer:
    # Random credentials per container: nothing to commit, nothing that
    # outlives the run.
    return PostgresContainer(
        POSTGRES_IMAGE,
        username="canvas",
        password=secrets.token_hex(16),
        dbname="canvas",
        driver=None,
    ).start()


def _start_redis() -> RedisContainer:
    return RedisContainer(REDIS_IMAGE).start()


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> None:
    os.environ.update(FIXED_ENV)
    if _is_xdist_controller(early_config):
        os.environ.update(
            {
                "POSTGRES_HOST": "unused",
                "POSTGRES_DB": "unused",
                "POSTGRES_USER": "unused",
                "POSTGRES_PASSWORD": "unused",
                "REDIS_HOST": "unused",
                "REDIS_PORT": "0",
                "JWKS_URL": "http://unused",
            }
        )
        return

    # One after the other: started together, both race to create the Ryuk
    # reaper container and the loser fails on a name conflict.
    users.start()
    pg = _start_postgres()
    redis = _start_redis()
    _started.extend([pg, redis])

    postgres_address = f"{pg.get_container_host_ip()}:{pg.get_exposed_port(5432)}"
    redis_host = redis.get_container_host_ip()
    redis_port = str(redis.get_exposed_port(6379))
    os.environ.update(
        {
            "POSTGRES_HOST": postgres_address,
            "POSTGRES_DB": pg.dbname,
            "POSTGRES_USER": pg.username,
            "POSTGRES_PASSWORD": pg.password,
            "REDIS_HOST": redis_host,
            "REDIS_PORT": redis_port,
            "JWKS_URL": users.jwks_url,
        }
    )
    (registry_dir() / f"{worker_id()}.json").write_text(
        json.dumps(
            {"postgres": postgres_address, "redis": f"{redis_host}:{redis_port}"}
        )
    )

    # The schema production gets: migrations, never metadata.create_all().
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=CANVAS,
        env=os.environ,
        check=True,
        capture_output=True,
    )


def pytest_unconfigure() -> None:
    # Ryuk reaps anything left if the run is killed; this is the tidy path.
    for container in _started:
        container.stop()
