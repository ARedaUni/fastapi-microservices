"""Gives each pytest worker its own backing stores, before the service imports.

A service's tests/containers.py is a pytest plugin (loaded with `-p`, so it runs
ahead of conftest.py) that calls start() from pytest_load_initial_conftests and
stop() from pytest_unconfigure. That ordering is the point: settings and
clients are read once, at import, so the environment has to be right before
anything under `app` loads.

The images match k8s/, so the tests run against the versions production runs.

Warm mode (TESTKIT_WARM=1, `make quick`) keeps each worker's containers between
runs, for an inner loop that doesn't pay their start-up every time. A reused
container is emptied to a cold run's state first, and one built from different
migrations is replaced rather than reused.
"""

import contextlib
import hashlib
import json
import logging
import os
import runpy
import secrets
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Sequence, Tuple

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
    """This worker's docker container of `kind`, for a test that needs it to stop
    answering (`.pause()`)."""
    return next(c for k, c in _started if k == kind)


def _warm() -> bool:
    return os.environ.get("TESTKIT_WARM") == "1"


def _is_xdist_controller(early_config: pytest.Config) -> bool:
    workers = getattr(early_config.known_args_namespace, "numprocesses", None)
    return bool(workers) and "PYTEST_XDIST_WORKER" not in os.environ


def _fingerprint(root: Path, image: str) -> str:
    """What a warm container was built from: its image and the migrations.

    Truncating keeps the schema, so a schema made by migrations that have since
    changed -- even a file edited in place -- must not be reused.
    """
    digest = hashlib.sha256(image.encode())
    for path in sorted((root / "migrations").rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            digest.update(str(path.relative_to(root)).encode() + path.read_bytes())
    return digest.hexdigest()[:16]


def _labels(service: str, kind: str, fingerprint: str) -> Dict[str, str]:
    return {
        "testkit.warm": "true",
        "testkit.service": service,
        "testkit.worker": worker_id(),
        "testkit.kind": kind,
        "testkit.fingerprint": fingerprint,
    }


def _reusable(labels: Dict[str, str]) -> Any:
    """Last run's container for this service, worker and kind, if it still fits.

    Anything else under those labels -- built from other migrations, stopped,
    or left paused by a run killed mid-test -- is removed, to be replaced.
    """
    import docker  # type: ignore[import-untyped]  # docker ships no stubs

    mine = [
        f"{k}={labels[k]}"
        for k in ("testkit.service", "testkit.worker", "testkit.kind")
    ]
    for c in docker.from_env().containers.list(all=True, filters={"label": mine}):
        if c.status == "running" and c.labels == {**c.labels, **labels}:
            return c
        c.remove(force=True, v=True)
    return None


def _psql(c: Any, sql: str) -> Any:
    env = dict(e.split("=", 1) for e in c.attrs["Config"]["Env"])
    return c.exec_run(
        ["psql", "-U", env["POSTGRES_USER"], "-d", env["POSTGRES_DB"]]
        + ["-tAv", "ON_ERROR_STOP=1", "-c", sql]
    )


def _migrated(c: Any) -> bool:
    """Whether last run's migrate finished. The fingerprint can't say: a run
    stopped mid-migrate, or failed on app code it imports, leaves the same one."""
    done = _psql(c, "SELECT count(*) FROM alembic_version")
    return done.exit_code == 0 and done.output.strip() != b"0"


def _empty(kind: str, c: Any) -> None:
    """Back to how a cold run finds it: no rows (the schema stays), no keys."""
    if kind == "postgres":
        done = _psql(c, _TRUNCATE)
    else:
        done = c.exec_run(["redis-cli", "FLUSHALL"])
    if done.exit_code:
        raise RuntimeError(f"emptying warm {kind} failed:\n{done.output.decode()}")


# Every table but alembic_version, which records the schema truncating keeps.
_TRUNCATE = """DO $$ DECLARE tables text; BEGIN
  SELECT string_agg(format('%I.%I', schemaname, tablename), ', ') INTO tables
  FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version';
  IF tables IS NOT NULL THEN
    EXECUTE 'TRUNCATE ' || tables || ' RESTART IDENTITY CASCADE';
  END IF;
END $$"""


def _new(kind: str, service: str, labels: Dict[str, str]) -> Any:
    if kind == "postgres":
        from testcontainers.postgres import PostgresContainer

        # Random password per container: nothing to commit, nothing that
        # outlives the container.
        tc: Any = PostgresContainer(
            POSTGRES_IMAGE,
            username=service,
            password=secrets.token_hex(16),
            dbname=service,
            driver=None,
        )
    else:
        from testcontainers.redis import RedisContainer

        tc = RedisContainer(REDIS_IMAGE)
    if labels:
        tc.with_kwargs(labels=labels)
    return tc.start().get_wrapped_container()


def _exported(kind: str, c: Any) -> Dict[str, str]:
    """What the service reads to reach `c`, from the container itself, so a new
    container and a reused one are described the same way."""
    from testcontainers.core.docker_client import DockerClient

    c.reload()
    host = DockerClient().host()
    if kind == "postgres":
        env = dict(e.split("=", 1) for e in c.attrs["Config"]["Env"])
        port = c.attrs["NetworkSettings"]["Ports"]["5432/tcp"][0]["HostPort"]
        return {
            "POSTGRES_HOST": f"{host}:{port}",
            "POSTGRES_DB": env["POSTGRES_DB"],
            "POSTGRES_USER": env["POSTGRES_USER"],
            "POSTGRES_PASSWORD": env["POSTGRES_PASSWORD"],
        }
    port = c.attrs["NetworkSettings"]["Ports"]["6379/tcp"][0]["HostPort"]
    return {"REDIS_HOST": host, "REDIS_PORT": port}


_IMAGES = {"postgres": POSTGRES_IMAGE, "redis": REDIS_IMAGE}


def _store(kind: str, service: str, root: Path) -> Tuple[Dict[str, str], bool]:
    """This worker's `kind`, and whether it is last run's, reused."""
    labels: Dict[str, str] = {}
    c = None
    if _warm():
        labels = _labels(service, kind, _fingerprint(root, _IMAGES[kind]))
        c = _reusable(labels)
        if c is not None and kind == "postgres" and not _migrated(c):
            c.remove(force=True, v=True)
            c = None
        if c is not None:
            _empty(kind, c)
    reused = c is not None
    if c is None:
        c = _new(kind, service, labels)
    _started.append((kind, c))
    return _exported(kind, c), reused


@contextlib.contextmanager
def _logging_kept() -> Iterator[None]:
    """Undo what a step does to this process's logging.

    alembic's env.py calls fileConfig(), which disables every logger that
    already exists -- the app's among them, for the rest of the run.
    """
    loggers = logging.Logger.manager.loggerDict

    def every() -> Dict[str, logging.Logger]:
        found = {n: lg for n, lg in loggers.items() if isinstance(lg, logging.Logger)}
        return {**found, "": logging.getLogger()}

    before = {
        n: (lg.level, lg.handlers[:], lg.propagate, lg.disabled)
        for n, lg in every().items()
    }
    try:
        yield
    finally:
        for name, lg in every().items():
            level, handlers, propagate, disabled = before.get(
                name, (lg.level, lg.handlers[:], lg.propagate, False)
            )
            lg.setLevel(level)
            lg.handlers[:] = handlers
            lg.propagate = propagate
            lg.disabled = disabled


def _run(step: Sequence[str], root: Path) -> None:
    """`python -m <step>` in `root`, but in this process: no second interpreter
    importing the app all over again."""
    module, *args = step
    saved = sys.argv, os.getcwd(), list(sys.path)
    sys.argv = [module, *args]
    os.chdir(root)
    sys.path.insert(0, str(root))
    try:
        with _logging_kept():
            runpy.run_module(module, run_name="__main__", alter_sys=True)
    except SystemExit as exit:
        if exit.code not in (None, 0):
            raise RuntimeError(f"`python -m {' '.join(step)}` exited {exit.code}")
    finally:
        sys.argv, cwd, sys.path[:] = saved
        os.chdir(cwd)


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
    migrate: Sequence[str] = ("alembic", "upgrade", "head"),
    seed: Sequence[Sequence[str]] = (),
) -> None:
    """Start this worker's `stores`, export their addresses, then set them up.

    `env` is the service's fixed settings, set on every process. `migrate` and
    each `seed` step are what `python -m` would run in `root`, run here
    instead. Migrating builds the schema the way production gets it, never
    metadata.create_all(); a reused warm Postgres is already at that schema
    (its fingerprint says so), so it skips this. The seed runs every time:
    emptying a warm store removed last run's.
    """
    stores = list(stores)
    os.environ.update(env)
    if _is_xdist_controller(early_config):
        for kind in stores:
            os.environ.update(_PLACEHOLDERS[kind])
        return

    if _warm():
        from testcontainers.core.config import testcontainers_config

        # The reaper would remove them when this run ends; warm ones outlive it,
        # until `make stores-down`.
        testcontainers_config.ryuk_disabled = True

    # One after the other: started together, they race to create the Ryuk
    # reaper container and the loser fails on a name conflict.
    exported: Dict[str, str] = {}
    migrated = False
    for kind in stores:
        found, reused = _store(kind, service, root)
        exported.update(found)
        migrated = migrated or (kind == "postgres" and reused)
    os.environ.update(exported)
    (registry_dir() / f"{worker_id()}.json").write_text(
        json.dumps({kind: _address(kind, exported) for kind in stores})
    )

    if "postgres" in stores and not migrated:
        _run(migrate, root)
    for step in seed:
        _run(step, root)


def stop() -> None:
    if _warm():
        return  # kept for the next run
    # Ryuk reaps anything left if the run is killed; this is the tidy path.
    for _, c in _started:
        c.remove(force=True, v=True)
