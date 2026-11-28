"""Gives each pytest worker its own backing stores, before the service imports.

A service's tests/containers.py is a pytest plugin (loaded with `-p`, so it runs
ahead of conftest.py) that calls start() from pytest_load_initial_conftests and
stop() from pytest_unconfigure. That ordering is the point: settings and
clients are read once, at import, so the environment has to be right before
anything under `app` loads.

The images match k8s/, so the tests run against the versions production runs.
"""

import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence

import pytest

POSTGRES_IMAGE = "postgres:12"  # k8s/postgres.yaml
REDIS_IMAGE = "redis:alpine"  # k8s/redis.yaml

# What a service reads for each store. A worker gets real values; the xdist
# controller only hands tests out, but it imports conftest.py, so the settings
# must still parse.
_PLACEHOLDERS = {
    "postgres": {
        "POSTGRES_HOST": "unused",
        "POSTGRES_DB": "unused",
        "POSTGRES_USER": "unused",
        "POSTGRES_PASSWORD": "unused",
    },
    "redis": {"REDIS_HOST": "unused", "REDIS_PORT": "0"},
}

_started: List[Any] = []


def worker_id() -> str:
    return os.environ.get("PYTEST_XDIST_WORKER", "main")


def registry_dir() -> Path:
    """Shared by every worker in one run, so a test can see all their addresses."""
    run = os.environ.get("PYTEST_XDIST_TESTRUNUID", f"pid{os.getppid()}")
    path = Path(tempfile.gettempdir()) / f"integration-{run}"
    path.mkdir(exist_ok=True)
    return path


def registry_entry() -> Dict[str, str]:
    return json.loads((registry_dir() / f"{worker_id()}.json").read_text())


def container(kind: str) -> Any:
    """This worker's container of `kind`, for a test that needs it to stop answering."""
    return next(c for k, c in _started if k == kind)


def _is_xdist_controller(early_config: pytest.Config) -> bool:
    workers = getattr(early_config.known_args_namespace, "numprocesses", None)
    return bool(workers) and "PYTEST_XDIST_WORKER" not in os.environ


def _postgres(service: str) -> Dict[str, str]:
    from testcontainers.postgres import PostgresContainer

    # Random password per container: nothing to commit, nothing that outlives
    # the run.
    pg = PostgresContainer(
        POSTGRES_IMAGE,
        username=service,
        password=secrets.token_hex(16),
        dbname=service,
        driver=None,
    ).start()
    _started.append(("postgres", pg))
    return {
        "POSTGRES_HOST": f"{pg.get_container_host_ip()}:{pg.get_exposed_port(5432)}",
        "POSTGRES_DB": pg.dbname,
        "POSTGRES_USER": pg.username,
        "POSTGRES_PASSWORD": pg.password,
    }


def _redis(service: str) -> Dict[str, str]:
    from testcontainers.redis import RedisContainer

    redis = RedisContainer(REDIS_IMAGE).start()
    _started.append(("redis", redis))
    return {
        "REDIS_HOST": redis.get_container_host_ip(),
        "REDIS_PORT": str(redis.get_exposed_port(6379)),
    }


_STARTERS = {"postgres": _postgres, "redis": _redis}


def _address(kind: str, env: Dict[str, str]) -> str:
    if kind == "postgres":
        return env["POSTGRES_HOST"]
    return f"{env['REDIS_HOST']}:{env['REDIS_PORT']}"


def start(
    early_config: pytest.Config,
    *,
    service: str,
    root: Path,
    stores: Iterable[str],
    env: Dict[str, str],
    setup: Sequence[Sequence[str]] = (("-m", "alembic", "upgrade", "head"),),
) -> None:
    """Start this worker's `stores`, export their addresses, then run `setup`.

    `env` is the service's fixed settings, set on every process. Each `setup`
    entry is the arguments to one `python` run in `root` -- by default the
    migrations, so the schema is the one production gets, never
    metadata.create_all().
    """
    stores = list(stores)
    os.environ.update(env)
    if _is_xdist_controller(early_config):
        for kind in stores:
            os.environ.update(_PLACEHOLDERS[kind])
        return

    # One after the other: started together, they race to create the Ryuk
    # reaper container and the loser fails on a name conflict.
    exported: Dict[str, str] = {}
    for kind in stores:
        exported.update(_STARTERS[kind](service))
    os.environ.update(exported)
    (registry_dir() / f"{worker_id()}.json").write_text(
        json.dumps({kind: _address(kind, exported) for kind in stores})
    )

    for args in setup:
        done = subprocess.run(
            [sys.executable, *args],
            cwd=root,
            env=os.environ,
            capture_output=True,
            text=True,
        )
        if done.returncode:
            raise RuntimeError(f"`python {' '.join(args)}` failed:\n{done.stderr}")


def stop() -> None:
    # Ryuk reaps anything left if the run is killed; this is the tidy path.
    for _, c in _started:
        c.stop()
