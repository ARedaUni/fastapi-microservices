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

USERS = Path(__file__).resolve().parent.parent


def test_this_worker_talks_to_its_own_postgres():
    assert os.environ["POSTGRES_HOST"] == containers.registry_entry()["postgres"]


def test_no_two_workers_share_a_postgres():
    addresses = [
        json.loads(p.read_text())["postgres"]
        for p in containers.registry_dir().glob("*.json")
    ]
    assert len(addresses) == len(set(addresses))


async def test_the_schema_is_the_migrated_one():
    head = ScriptDirectory.from_config(
        Config(str(USERS / "alembic.ini"))
    ).get_current_head()
    async with SessionLocal() as s:
        version = await s.scalar(text("SELECT version_num FROM alembic_version"))
    assert version == head


def test_no_test_replaces_a_collaborator():
    """Postgres runs for real, and every test reaches it through the app's own
    sessions; a fake has to be argued in here.
    """
    replaced = []
    for path in sorted(Path(__file__).parent.glob("*.py")):
        if path.name == Path(__file__).name:
            continue
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            if (
                "monkeypatch" + ".setattr(" in line
                or "dependency_overrides" + "[" in line
            ):
                replaced.append(f"{path.name}:{number}: {line.strip()}")
    assert replaced == []
