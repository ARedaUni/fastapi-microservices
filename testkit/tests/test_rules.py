"""The integration-testing rules, checked against every service.

A service is any top-level directory with a pyproject.toml and an app/, so a new
one is held to these from the moment it exists: nothing to register, nothing to
copy. Source is read, never imported, so this needs no Docker and none of a
service's dependencies, and it runs first in `make integration`.
"""

import ast
from pathlib import Path
from typing import Iterator, List, Set

import pytest

REPO = Path(__file__).resolve().parents[2]
SERVICES = sorted(
    p.parent.name for p in REPO.glob("*/pyproject.toml") if (p.parent / "app").is_dir()
)
STUBS = sorted(
    p.stem
    for p in (REPO / "testkit/testkit/stubs").glob("*.py")
    if p.stem != "__init__"
)

# A test standing up its own copy of another service, instead of testkit's.
HAND_MADE = {
    "BaseHTTPRequestHandler",
    "HTTPServer",
    "ThreadingHTTPServer",
    "MockTransport",
}
FAKING_LIBRARIES = {
    "http.server",
    "respx",
    "responses",
    "aioresponses",
    "pytest_httpserver",
}
MOCKING_LIBRARIES = {"unittest.mock", "mock"}


def _sources(service: str) -> Iterator[Path]:
    yield from sorted((REPO / service / "tests").rglob("*.py"))


def _findings(service: str, check) -> List[str]:
    found = []
    for path in _sources(service):
        for node in ast.walk(ast.parse(path.read_text(), str(path))):
            what = check(node)
            if what:
                found.append(f"{path.relative_to(REPO)}:{node.lineno}: {what}")
    return found


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def test_services_are_found():
    """Every rule below is parametrised over these; none found would pass them all."""
    assert SERVICES


@pytest.mark.parametrize("service", SERVICES)
def test_the_service_starts_its_stores_through_testkit(service: str):
    """Real stores, one set per worker, started the one way (testkit/containers.py)."""
    declaration = REPO / service / "tests" / "containers.py"
    assert declaration.is_file(), f"{service} has no tests/containers.py"
    assert "containers.start(" in declaration.read_text(), (
        f"{service}/tests/containers.py does not call testkit's containers.start()"
    )


def _imports(node: ast.AST, libraries: Set[str]) -> str:
    """The first of `libraries` (or a submodule of one) that `node` imports."""
    if isinstance(node, ast.Import):
        modules = [a.name for a in node.names]
    elif isinstance(node, ast.ImportFrom) and node.module:
        modules = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
    else:
        return ""
    hits = [
        m for m in modules for lib in libraries if m == lib or m.startswith(lib + ".")
    ]
    return f"imports {hits[0]}" if hits else ""


def _stand_in(node: ast.AST) -> str:
    if _name(node) in HAND_MADE:
        return f"uses {_name(node)}"
    return _imports(node, FAKING_LIBRARIES)


@pytest.mark.parametrize("service", SERVICES)
def test_no_service_stands_in_for_another_itself(service: str):
    """A service another one calls is stood in for by testkit/stubs/<it>.py only,
    which that service checks. A stand-in in a consumer's tests is checked by no one.
    """
    assert _findings(service, _stand_in) == []


def _replaced(node: ast.AST) -> str:
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "setattr"
        and _name(node.func.value) == "monkeypatch"
    ):
        return "monkeypatch.setattr"
    if (
        isinstance(node, ast.Subscript)
        and _name(node.value) == "dependency_overrides"
        and _name(node.slice) != "get_session"
    ):
        # get_session is the one allowed: an override of it still hands the app
        # a real session, only one whose transaction the test controls.
        return f"overrides {_name(node.slice) or 'a dependency'}"
    return _imports(node, MOCKING_LIBRARIES)


@pytest.mark.parametrize("service", SERVICES)
def test_no_test_replaces_a_collaborator(service: str):
    """Stores and the app run for real; a fake has to be argued in here."""
    assert _findings(service, _replaced) == []


@pytest.mark.parametrize("stub", STUBS)
def test_a_stand_in_is_checked_by_the_service_it_stands_in_for(stub: str):
    """testkit/stubs/<provider>.py is <provider>/, as far as a consumer can tell.

    Until <provider>/ is built it is the consumer's guess, and passes. From the
    moment it exists, <provider> has to ask itself and the stand-in the same
    questions, so the guess becomes the contract.
    """
    if stub not in SERVICES:
        return  # provider not built yet
    check = REPO / stub / "tests" / "test_stand_in.py"
    assert check.is_file(), f"{stub} does not check testkit/stubs/{stub}.py"
    assert f"testkit.stubs.{stub}" in check.read_text(), (
        f"{stub}/tests/test_stand_in.py does not use testkit.stubs.{stub}"
    )


LOOPS = (ast.While, ast.For, ast.AsyncFor)
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _fixed_sleeps(tree: ast.AST) -> Iterator[int]:
    """Lines that sleep a fixed time outside a loop in their own function.

    Inside a loop it is a poll interval: the loop waits on something it can
    see. sleep(0) only yields. Anything else is a guess at how long it takes.
    """

    def visit(node: ast.AST, looping: bool) -> Iterator[int]:
        if isinstance(node, SCOPES):
            looping = False
        if (
            isinstance(node, ast.Call)
            and _name(node.func) == "sleep"
            and not looping
            and not (
                node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == 0
            )
        ):
            yield node.lineno
        for child in ast.iter_child_nodes(node):
            yield from visit(child, looping or isinstance(node, LOOPS))

    yield from visit(tree, False)


@pytest.mark.parametrize("service", SERVICES)
def test_no_test_orders_events_by_sleeping(service: str):
    """A fixed sleep is too short on a loaded runner and too long everywhere else."""
    found = [
        f"{path.relative_to(REPO)}:{line}"
        for path in _sources(service)
        for line in _fixed_sleeps(ast.parse(path.read_text(), str(path)))
    ]
    assert found == []
