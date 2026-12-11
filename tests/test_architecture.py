"""Architecture & dependency-injection boundary tests using AST parsing."""

import ast
from pathlib import Path
import re
from unittest.mock import MagicMock

from core.protocols import (
    AIEngineProtocol,
    DBProtocol,
    SubtitleEngineProtocol,
    VideoEngineProtocol,
)

ROOT = Path(__file__).resolve().parent.parent


def test_core_has_no_streamlit_dependency():
    """Verify core/ has no streamlit imports and no st.* calls via AST & word-boundary regex."""
    core_dir = ROOT / "core"
    st_call_re = re.compile(r"(?<![a-zA-Z0-9_])st\.")

    for py_file in core_dir.glob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(py_file))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("streamlit"), (
                        f"Forbidden import '{alias.name}' in {py_file.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("streamlit"), (
                    f"Forbidden from-import '{node.module}' in {py_file.name}"
                )
            elif isinstance(node, ast.Attribute):
                if isinstance(node.value, ast.Name) and node.value.id == "st":
                    raise AssertionError(f"Forbidden 'st.{node.attr}' in {py_file.name}")

        assert not st_call_re.search(content), f"Forbidden 'st.' reference in {py_file.name}"


def test_app_has_no_top_level_concrete_engine_or_db_imports():
    """Verify app.py top-level AST has no imports of concrete engines, db, or adapters."""
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(app_src, filename="app.py")
    forbidden_top_level = {
        "ai_engine",
        "db",
        "video_engine",
        "subtitle_engine",
        "adapters",
        "infra",
        "infra.adapters",
    }

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name not in forbidden_top_level, (
                    f"Top-level import '{alias.name}' violates DI boundary"
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module not in forbidden_top_level, (
                f"Top-level from-import '{node.module}' violates DI boundary"
            )


def test_mock_implementations_satisfy_runtime_protocols():
    """Verify all four Protocols can be satisfied by spec'd mocks."""
    assert isinstance(MagicMock(spec=AIEngineProtocol), AIEngineProtocol)
    assert isinstance(MagicMock(spec=VideoEngineProtocol), VideoEngineProtocol)
    assert isinstance(MagicMock(spec=SubtitleEngineProtocol), SubtitleEngineProtocol)
    assert isinstance(MagicMock(spec=DBProtocol), DBProtocol)
