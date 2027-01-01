"""Tests for config, scope, models, tiers, session, tools."""


import pytest

from ghostshell.config import HARD_BLOCKED_PATTERNS, Settings
from ghostshell.scope import Scope, check_scope, extract_targets, load_scope


def test_settings_defaults():
    s = Settings()
    assert s.workspace_root().exists()
    assert s.auto_approve is False


def test_resolve_workspace(tmp_path):
    s = Settings()
    new = s.resolve_workspace(str(tmp_path / "ws"))
    assert new.exists()
    assert s.workspace_root() == new


def test_scope_extract_targets():
    targets = extract_targets("curl http://example.com/api and ping 10.0.0.5")
    assert "example.com" in targets
    assert "10.0.0.5" in targets


def test_scope_check_warns_outside():
    scope = Scope(workspace=None, targets=["127.0.0.1", "10.0.0.0/24"])
    assert check_scope("curl http://example.com", scope)
    assert not check_scope("curl http://127.0.0.1:8000", scope)
    assert not check_scope("ping 10.0.0.99", scope)


def test_scope_check_inactive():
    scope = Scope(workspace=None, targets=[])
    assert check_scope("curl http://example.com", scope) == []


def test_load_scope_missing(tmp_path):
    assert load_scope(tmp_path).active is False


def test_load_scope_present(tmp_path):
    (tmp_path / "scope.yaml").write_text(
        "authorized_targets:\n  - 127.0.0.1\n  - example.com\n")
    scope = load_scope(tmp_path)
    assert scope.active
    assert "example.com" in scope.targets


def test_hard_blocked_patterns_present():
    assert "rm -rf /" in HARD_BLOCKED_PATTERNS


def test_safe_name(tmp_path):
    from ghostshell import session as sess
    s = Settings()
    s.resolve_workspace(str(tmp_path))
    hist = [{"role": "user", "content": "hi"}]
    path = sess.save_session(s, hist, "my test session!")
    assert path.name == "my_test_session.json"
    assert sess.load_session(s, "my_test_session") == hist
    names = [x["name"] for x in sess.list_sessions(s)]
    assert "my test session!" in names


def test_model_tiers(tmp_path, monkeypatch):
    from ghostshell import model_tiers
    fake = tmp_path / "tiers.json"
    monkeypatch.setattr(model_tiers, "TIERS_FILE", fake)
    model_tiers.set_tier("model/a", "free")
    assert model_tiers.get_tier("model/a") == "free"
    groups = model_tiers.apply_tiers({"untagged": ["model/a", "model/b"]})
    assert groups["free"] == ["model/a"]
    assert groups["untagged"] == ["model/b"]
    with pytest.raises(ValueError):
        model_tiers.set_tier("model/a", "expensive")


def test_tools_safe_path_blocks_traversal(tmp_path):
    from ghostshell.tools import ToolDenied, _safe_path
    s = Settings()
    s.resolve_workspace(str(tmp_path))
    with pytest.raises(ToolDenied):
        _safe_path(s, "../outside.txt")


def test_tools_hard_block(tmp_path):
    from ghostshell.tools import make_dispatcher
    s = Settings()
    s.resolve_workspace(str(tmp_path))
    d = make_dispatcher(s, lambda a, b: True)
    result = d["run_shell"]({"command": "rm -rf /"})
    assert "REFUSED" in result


def test_tools_write_read_roundtrip(tmp_path):
    from ghostshell.tools import make_dispatcher
    s = Settings()
    s.resolve_workspace(str(tmp_path))
    d = make_dispatcher(s, lambda a, b: True)
    out = d["write_file"]({"path": "a/b.txt", "content": "hello"})
    assert "wrote" in out
    assert d["read_file"]({"path": "a/b.txt"}) == "hello"


def test_tools_confirm_declined(tmp_path):
    from ghostshell.tools import ToolDenied, make_dispatcher
    s = Settings()
    s.resolve_workspace(str(tmp_path))
    d = make_dispatcher(s, lambda a, b: False)
    with pytest.raises(ToolDenied):
        d["write_file"]({"path": "x.txt", "content": "nope"})


def test_audit_log_written(tmp_path):
    from ghostshell.tools import make_dispatcher
    s = Settings()
    s.resolve_workspace(str(tmp_path))
    d = make_dispatcher(s, lambda a, b: True)
    d["write_file"]({"path": "audit.txt", "content": "x"})
    log = s.audit_log_path().read_text(encoding="utf-8")
    assert "| write |" in log
