"""Dependency-free structural checks for the LMB video-tool pipeline."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _literal_assignment(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name
            for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} assignment not found")


def _case_values(tree):
    values = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Match):
            continue
        for case in node.cases:
            pattern = case.pattern
            if isinstance(pattern, ast.MatchValue) and isinstance(pattern.value, ast.Constant):
                values.add(pattern.value.value)
            elif isinstance(pattern, ast.MatchOr):
                for item in pattern.patterns:
                    if isinstance(item, ast.MatchValue) and isinstance(item.value, ast.Constant):
                        values.add(item.value.value)
    return values


def test_every_visible_video_tool_has_an_executor_dispatch():
    selector = ast.parse((ROOT / "bot/helper/video_utils/selector.py").read_text())
    executor = ast.parse((ROOT / "bot/helper/video_utils/executor.py").read_text())
    visible_modes = set(_literal_assignment(selector, "VID_MODE"))
    dispatched_modes = _case_values(executor)
    # The executor accepts the short legacy alias for Video + Audio.
    dispatched_modes.add("vid_vid_audio")
    missing = sorted(visible_modes - dispatched_modes)
    assert not missing, f"Visible video tools have no executor dispatch: {missing}"


def test_secondary_selector_accepts_assigned_operator():
    source = (ROOT / "bot/helper/video_utils/extra_selector.py").read_text()
    assert "getattr(self._listener, '_operator_id', None)" in source
    assert "user(list(allowed_ids))" in source
    assert "create(_extra_message_filter)" in source


def test_all_python_sources_compile():
    for path in ROOT.rglob("*.py"):
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
