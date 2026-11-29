"""Warm stores (`make quick`): the same containers as last run, in a cold run's state.

Each start() below is one `make quick` run. They use a service name of their
own, so a developer's real warm containers are never touched.
"""

import logging
import os
import secrets
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator, List, Tuple

import docker
import pytest
from testkit import containers

# What start() reads from pytest's early config: no -n, so not a controller.
ONE_PROCESS: Any = SimpleNamespace(
    known_args_namespace=SimpleNamespace(numprocesses=None)
)


@pytest.fixture()
def service(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("TESTKIT_WARM", "1")
    saved = dict(os.environ)
    name = f"warmcheck{secrets.token_hex(3)}"
    yield name
    os.environ.clear()
    os.environ.update(saved)
    for c in docker.from_env().containers.list(
        all=True, filters={"label": f"testkit.service={name}"}
    ):
        c.remove(force=True, v=True)


# Stand-ins for `alembic upgrade head` and a seed script: each notes the step
# and the process it ran in.
LOGS = "import os, pathlib\npathlib.Path('steps.log').open('a').write(f'{STEP} {os.getpid()}\\n')\n"

# What alembic leaves behind once it reaches head.
MIGRATES = """
import os
from testkit import containers
containers.container("postgres").exec_run(["psql", "-U", os.environ["POSTGRES_USER"],
    "-d", os.environ["POSTGRES_DB"], "-c",
    "CREATE TABLE alembic_version (version_num text); INSERT INTO alembic_version VALUES ('head')"])
"""


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    (tmp_path / "migrations").mkdir()
    (tmp_path / "migrations" / "0001.py").write_text("first")
    (tmp_path / "migrated.py").write_text("STEP = 'migrated'\n" + LOGS + MIGRATES)
    (tmp_path / "seeded.py").write_text("STEP = 'seeded'\n" + LOGS)
    return tmp_path


def steps(root: Path) -> List[str]:
    return (root / "steps.log").read_text().split()[::2]


def run(service: str, root: Path) -> Tuple[Any, Any]:
    """One `make quick`: a fresh process, so nothing held over in memory."""
    containers._started.clear()
    containers.start(
        ONE_PROCESS,
        service=service,
        root=root,
        stores=["postgres", "redis"],
        env={},
        migrate=("migrated",),
        seed=[("seeded",)],
    )
    return containers.container("postgres"), containers.container("redis")


def psql(pg: Any, sql: str) -> str:
    done = pg.exec_run(
        [
            "psql",
            "-U",
            os.environ["POSTGRES_USER"],
            "-d",
            os.environ["POSTGRES_DB"],
            "-tAv",
            "ON_ERROR_STOP=1",
            "-c",
            sql,
        ]
    )
    assert done.exit_code == 0, done.output.decode()
    return done.output.decode().strip()


def test_a_warm_run_reuses_the_containers_and_finds_them_empty(service, root):
    pg, redis = run(service, root)
    psql(pg, "CREATE TABLE notes (id serial, body text)")
    psql(pg, "INSERT INTO notes (body) VALUES ('left by the last run')")
    redis.exec_run(["redis-cli", "SET", "left", "by the last run"])

    again, redis_again = run(service, root)

    assert (again.id, redis_again.id) == (pg.id, redis.id)
    assert psql(again, "SELECT count(*) FROM notes") == "0"
    assert psql(again, "SELECT version_num FROM alembic_version") == "head"
    psql(again, "INSERT INTO notes (body) VALUES ('this run')")
    assert psql(again, "SELECT id FROM notes") == "1"  # as a cold run numbers it
    assert redis_again.exec_run(["redis-cli", "DBSIZE"]).output.strip() == b"0"


def test_a_changed_migration_replaces_the_database(service, root):
    pg, _ = run(service, root)

    (root / "migrations" / "0001.py").write_text("edited in place")
    again, _ = run(service, root)

    assert again.id != pg.id
    assert (
        docker.from_env().containers.list(all=True, filters={"id": pg.id}) == []
    )  # replaced, not left behind


def test_a_warm_run_skips_migrating_but_still_seeds(service, root):
    run(service, root)
    run(service, root)

    # Emptying kept the schema, so only the first run migrates; the seed went
    # with the rows, so both runs seed.
    assert steps(root) == ["migrated", "seeded", "seeded"]


def test_a_migration_that_failed_runs_again_next_time(service, root):
    """Stopped mid-migrate (Ctrl-C), or failed on app code it imports: either
    way migrations/ is unchanged, so the fingerprint alone would call the
    database ready."""
    migrates = (root / "migrated.py").read_text()
    (root / "migrated.py").write_text("raise SystemExit(1)")
    with pytest.raises(RuntimeError):
        run(service, root)

    (root / "migrated.py").write_text(migrates)
    run(service, root)

    assert steps(root) == ["migrated", "seeded"]


def test_setup_runs_in_this_process(service, root):
    run(service, root)

    pids = (root / "steps.log").read_text().split()[1::2]
    assert pids == [str(os.getpid())] * 2


def test_a_step_that_reconfigures_logging_leaves_the_runs_logging_alone(service, root):
    """alembic's env.py calls fileConfig(), which disables every logger already
    made -- the app's, for the rest of the run, if nothing undid it."""
    app_logger = logging.getLogger("app.made.before.setup")
    (root / "migrated.py").write_text(
        "import logging.config\nlogging.config.dictConfig({'version': 1})\n"
    )

    run(service, root)

    assert not app_logger.disabled
