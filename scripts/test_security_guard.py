"""Regression checks for the repository infection's startup and index paths."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


spec = importlib.util.spec_from_file_location("repository_guard", Path(__file__).with_name("security_guard.py"))
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


@pytest.mark.parametrize("setting", [True, "on"])
def test_workspace_auto_tasks_are_detected_without_a_tasks_file(tmp_path, setting):
    directory = tmp_path / ".vscode"
    directory.mkdir()
    (directory / "settings.json").write_text(json.dumps({
        "task.allowAutomaticTasks": setting,
        "tasks": {"runOn": "folderOpen", "command": "unapproved-command"},
    }))
    assert len(guard.check_vscode_tasks(tmp_path)) == 2
    (directory / "settings.json").write_text(json.dumps({"task.allowAutomaticTasks": "off"}))
    assert guard.check_vscode_tasks(tmp_path) == []


def test_tracked_dropper_is_rejected_even_when_missing_from_the_worktree(tmp_path, monkeypatch):
    monkeypatch.setattr(guard.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=".vscode/eslint\n.vscode/tasks.json\n"))
    errors = guard.check_git_tracked_secrets(tmp_path)
    assert len(errors) == 2
    assert all("git index" in error for error in errors)


def test_each_cleaned_build_configuration_has_no_dropper_markers():
    root = Path(__file__).resolve().parent.parent
    assert json.loads((root / ".vscode/settings.json").read_text(encoding="utf-8-sig"))["task.allowAutomaticTasks"] == "off"
    assert guard.check_vscode_tasks(root) == []
    assert guard.check_package_json_hooks(root) == []
    # Ignore generated scanner fixtures: the real restored configurations are the
    # entry points that previously executed the appended loader.
    for name in [
        "Mabdel Website/eslint.config.js", "Mabdel Website/vite.config.js",
        "madbel-dashboard/eslint.config.js", "madbel-dashboard/vite.config.js",
        "madbel-dashboard/postcss.config.js", "madbel-dashboard/tailwind.config.js",
        "madbel-mobile/metro.config.js", "madbel-mobile/tailwind.config.js",
    ]:
        content = (root / name).read_text(encoding="utf-8")
        assert not any(pattern.search(content) for pattern, _ in guard.SUSPICIOUS_PATTERNS), name
