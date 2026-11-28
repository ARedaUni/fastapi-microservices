"""The suite's own footing: whose database this is, and how it was built.

If these fail, every other result in the run is suspect -- a worker sharing
another's Postgres, or a schema made some way production never makes it.
"""

import json
import os
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from testkit import containers

from app.core.database import SessionLocal

CANVAS = Path(__file__).resolve().parent.parent


def test_this_worker_talks_to_its_own_containers():
    mine = containers.registry_entry()
    assert os.environ["POSTGRES_HOST"] == mine["postgres"]
    assert f"{os.environ['REDIS_HOST']}:{os.environ['REDIS_PORT']}" == mine["redis"]


def test_no_two_workers_share_a_container():
    entries = [
        json.loads(p.read_text()) for p in containers.registry_dir().glob("*.json")
    ]
    for kind in ("postgres", "redis"):
        addresses = [e[kind] for e in entries]
        assert len(addresses) == len(set(addresses)), f"two workers share {kind}"


async def test_the_schema_is_the_migrated_one():
    head = ScriptDirectory.from_config(
        Config(str(CANVAS / "alembic.ini"))
    ).get_current_head()
    async with SessionLocal() as s:
        version = await s.scalar(text("SELECT version_num FROM alembic_version"))
        constraint = await s.scalar(
            text(
                "SELECT conname FROM pg_constraint WHERE conname = 'no_overlapping_live_claims'"
            )
        )
    assert version == head
    assert constraint == "no_overlapping_live_claims"


def test_spec_1_adds_no_migration():
    """There is one canvas by design, so the schema is not reshaped to suit tests."""
    heads = ScriptDirectory.from_config(Config(str(CANVAS / "alembic.ini"))).get_heads()
    assert heads == ["5e2a9c1f7b30"]


def test_no_test_replaces_a_collaborator():
    """Postgres, Redis and users run for real; a fake has to be argued in here.

    The one override allowed is the race test's get_session: it still hands the
    API a real session, only one whose transaction began earlier.
    """
    replaced = []
    for path in sorted(Path(__file__).parent.glob("*.py")):
        if path.name == Path(__file__).name:
            continue
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            patched = "monkeypatch" + ".setattr(" in line
            overridden = (
                "dependency_overrides" + "[" in line and "get_session" not in line
            )
            if patched or overridden:
                replaced.append(f"{path.name}:{number}: {line.strip()}")
    assert replaced == []
