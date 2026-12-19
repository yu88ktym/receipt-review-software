"""GUI（src/app）とローカルAPI（src/local_api）のパッケージ境界のテスト。"""
from __future__ import annotations

import ast
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def _imported_top_levels(package: Path) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for path in package.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
        found[str(path.relative_to(ROOT))] = names
    return found


def test_gui_does_not_import_api_implementations_or_streamlit() -> None:
    forbidden = {"local_api", "receipt_api", "receipt_review_console", "streamlit"}
    violations = {path: names & forbidden for path, names in _imported_top_levels(SRC / "app").items()}
    assert {path: names for path, names in violations.items() if names} == {}


def test_local_api_does_not_import_gui() -> None:
    violations = {path: names & {"app"} for path, names in _imported_top_levels(SRC / "local_api").items()}
    assert {path: names for path, names in violations.items() if names} == {}


def test_gui_distribution_does_not_depend_on_streamlit() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert not [dep for dep in project.get("dependencies", []) if dep.lower().startswith("streamlit")]
