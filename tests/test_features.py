"""Tests for the v0.6.0 feature set: permissions, hooks, skills, custom
commands, findings, checkpoints, background tasks, repo map, web tools,
mission mode, sub-agents, MCP config, edit tool, and new web endpoints."""

import json

import pytest

from ghostshell.config import Settings


def make_settings(tmp_path):
    s = Settings()
    s.resolve_workspace(str(tmp_path))
    return s


# -- permissions ---------------------------------------------------------------

def test_permission_modes(tmp_path):
    from ghostshell import permissions as perms
    s = make_settings(tmp_path)
    assert perms.load_mode(s) == "default"
    perms.set_mode(s, "acceptEdits")
    assert perms.load_mode(s) == "acceptEdits"
    with pytest.raises(ValueError):
        perms.set_mode(s, "nope")


def test_permission_check_default(tmp_path):
    from ghostshell import permissions as perms
    s = make_settings(tmp_path)
    assert perms.check_tool(s, "read_file") == "allow"
    assert perms.check_tool(s, "write_file") == "ask"
    assert perms.check_tool(s, "run_shell") == "ask"


def test_permission_check_plan_mode(tmp_path):
    from ghostshell import permissions as perms
    s = make_settings(tmp_path)
    assert perms.check_tool(s, "write_file", mode="plan") == "deny"
    assert perms.check_tool(s, "read_file", mode="plan") == "allow"


def test_permission_check_accept_edits_and_yolo(tmp_path):
    from ghostshell import permissions as perms
    s = make_settings(tmp_path)
    assert perms.check_tool(s, "write_file", mode="acceptEdits") == "allow"
    assert perms.check_tool(s, "run_shell", mode="acceptEdits") == "ask"
    assert perms.check_tool(s, "run_shell", mode="yolo") == "allow"


def test_permission_rule_overrides_mode(tmp_path):
    from ghostshell import permissions as perms
    s = make_settings(tmp_path)
    perms.set_rule(s, "run_shell", "allow")
    assert perms.check_tool(s, "run_shell") == "allow"
    perms.set_rule(s, "read_file", "deny")
    assert perms.check_tool(s, "read_file") == "deny"


def test_dispatcher_denies_in_plan_mode(tmp_path):
    from ghostshell.tools import ToolDenied, make_dispatcher
    s = make_settings(tmp_path)
    (tmp_path / ".ghostshell").mkdir()
    (tmp_path / ".ghostshell" / "settings.json").write_text('{"permission_mode": "plan"}')
    d = make_dispatcher(s, lambda a, b: True)
    with pytest.raises(ToolDenied):
        d["write_file"]({"path": "x.txt", "content": "no"})
    assert d["read_file"]({"path": "nothing.txt"}).startswith("not a file")


# -- hooks ---------------------------------------------------------------------

def test_hooks_load_and_merge(tmp_path):
    from ghostshell.hooks import load_hooks
    s = make_settings(tmp_path)
    (tmp_path / ".ghostshell").mkdir()
    (tmp_path / ".ghostshell" / "settings.json").write_text(json.dumps({
        "hooks": {"pre_tool": [{"matcher": "write_file", "type": "command", "command": "echo hi"}]}}))
    hooks = load_hooks(s)
    assert len(hooks["pre_tool"]) == 1
    assert hooks["pre_tool"][0]["matcher"] == "write_file"


def test_hook_block_exit_code_2(tmp_path):
    from ghostshell.hooks import blocked_by, run_event
    s = make_settings(tmp_path)
    (tmp_path / ".ghostshell").mkdir()
    (tmp_path / ".ghostshell" / "settings.json").write_text(json.dumps({
        "hooks": {"pre_tool": [{"matcher": "*", "type": "command", "command": "exit 2"}]}}))
    results = run_event(s, "pre_tool", {"tool": "write_file", "args": {}})
    assert blocked_by(results) is not None


def test_hook_block_stops_tool(tmp_path):
    from ghostshell.tools import ToolDenied, make_dispatcher
    s = make_settings(tmp_path)
    (tmp_path / ".ghostshell").mkdir()
    (tmp_path / ".ghostshell" / "settings.json").write_text(json.dumps({
        "hooks": {"pre_tool": [{"matcher": "write_file", "type": "command", "command": "echo nope >&2; exit 2"}]}}))
    d = make_dispatcher(s, lambda a, b: True)
    with pytest.raises(ToolDenied, match="blocked by hook"):
        d["write_file"]({"path": "x.txt", "content": "no"})


# -- skills --------------------------------------------------------------------

def test_skills_frontmatter_and_load(tmp_path):
    from ghostshell.skills import load_skills, render_skill_index
    s = make_settings(tmp_path)
    skills_dir = tmp_path / ".ghostshell" / "skills" / "pdf"
    skills_dir.mkdir(parents=True)
    (skills_dir / "SKILL.md").write_text(
        "---\nname: pdf\ndescription: Build polished PDFs\n---\n\n# PDF steps\n1. do it")
    skills = load_skills(s)
    assert "pdf" in skills
    assert skills["pdf"].description == "Build polished PDFs"
    assert "do it" in skills["pdf"].body
    index = render_skill_index(skills)
    assert "pdf: Build polished PDFs" in index


def test_read_skill_tool(tmp_path):
    from ghostshell.tools import make_dispatcher
    s = make_settings(tmp_path)
    skills_dir = tmp_path / ".ghostshell" / "skills" / "deploy"
    skills_dir.mkdir(parents=True)
    (skills_dir / "SKILL.md").write_text(
        "---\ndescription: deploys things\n---\n\nrun deploy.sh")
    d = make_dispatcher(s, lambda a, b: True)
    assert "deploy.sh" in d["read_skill"]({"name": "deploy"})
    assert "no skill named" in d["read_skill"]({"name": "missing"})


# -- custom commands -----------------------------------------------------------

def test_custom_commands_load(tmp_path):
    from ghostshell.commands import all_commands, load_custom_commands
    s = make_settings(tmp_path)
    cmds_dir = tmp_path / ".ghostshell" / "commands"
    cmds_dir.mkdir(parents=True)
    (cmds_dir / "ship.md").write_text(
        "---\ndescription: ship the app\n---\nRun every test, then $ARGUMENTS, then deploy.")
    custom = load_custom_commands(s)
    assert "/ship" in custom
    assert "$ARGUMENTS" in custom["/ship"]["template"]
    assert "/ship" in all_commands(s)


# -- findings ------------------------------------------------------------------

def test_findings_record_and_report(tmp_path):
    from ghostshell import findings
    s = make_settings(tmp_path)
    findings.record_finding(s, "SQL injection in login", "critical",
                            evidence="app.py:42 string-concatenated query")
    findings.record_finding(s, "weak hash", "medium")
    items = findings.load_findings(s)
    assert len(items) == 2 and items[0]["id"] == 1
    report = findings.export_report(s)
    assert "SQL injection in login" in report
    assert "CRITICAL" in report
    assert findings.resolve_finding(s, 2) and items[1]["status"] in ("open", "resolved")
    assert findings.clear_findings(s) == 2
    assert findings.load_findings(s) == []


def test_record_finding_tool(tmp_path):
    from ghostshell.tools import make_dispatcher
    s = make_settings(tmp_path)
    d = make_dispatcher(s, lambda a, b: True)
    result = d["record_finding"]({"title": "bug", "severity": "high", "evidence": "x.py:1"})
    assert "finding #1" in result and "[high]" in result


# -- checkpoints ---------------------------------------------------------------

def test_checkpoint_snapshot_restore(tmp_path, monkeypatch):
    from ghostshell import checkpoint
    s = make_settings(tmp_path)
    fake_root = tmp_path / "ckpts"
    monkeypatch.setattr(checkpoint, "checkpoints_root", lambda settings: fake_root)

    (tmp_path / "a.txt").write_text("original")
    name = checkpoint.snapshot(s, "a.txt", "write")
    assert name
    (tmp_path / "a.txt").write_text("changed")
    result = checkpoint.restore(s)
    assert "restored a.txt" in result
    assert (tmp_path / "a.txt").read_text() == "original"
    assert len(checkpoint.list_checkpoints(s)) == 1


def test_checkpoint_delete_tombstone(tmp_path, monkeypatch):
    from ghostshell import checkpoint
    s = make_settings(tmp_path)
    fake_root = tmp_path / "ckpts"
    monkeypatch.setattr(checkpoint, "checkpoints_root", lambda settings: fake_root)

    # snapshot of an existing file, then delete: restore brings it back
    (tmp_path / "b.txt").write_text("here")
    checkpoint.snapshot(s, "b.txt", "delete")
    (tmp_path / "b.txt").unlink()
    result = checkpoint.restore(s)
    assert "restored b.txt" in result
    assert (tmp_path / "b.txt").read_text() == "here"

    # tombstone: snapshot of a file that did not exist, then it gets created;
    # restore removes it again
    checkpoint.snapshot(s, "new.txt", "write")
    (tmp_path / "new.txt").write_text("created after snapshot")
    result = checkpoint.restore(s)
    assert "removed new.txt" in result
    assert not (tmp_path / "new.txt").exists()


def test_rewind_via_tools(tmp_path, monkeypatch):
    from ghostshell import checkpoint
    from ghostshell.tools import make_dispatcher
    s = make_settings(tmp_path)
    fake_root = tmp_path / "ckpts"
    monkeypatch.setattr(checkpoint, "checkpoints_root", lambda settings: fake_root)

    d = make_dispatcher(s, lambda a, b: True)
    d["write_file"]({"path": "c.txt", "content": "v2"})
    assert (tmp_path / "c.txt").read_text() == "v2"
    # c.txt did not exist before the write, so the checkpoint is a tombstone:
    # rewind removes the file again
    restored = checkpoint.restore(s)
    assert restored and "removed c.txt" in restored
    assert not (tmp_path / "c.txt").exists()


# -- background tasks ----------------------------------------------------------

def test_background_task_lifecycle(tmp_path):
    from ghostshell.tasks import BackgroundTaskManager
    mgr = BackgroundTaskManager()
    task_id = mgr.start("echo hello-ghost", tmp_path)
    import time
    for _ in range(50):
        status = mgr.status(task_id)
        if status and not status["running"]:
            break
        time.sleep(0.1)
    assert mgr.status(task_id)["running"] is False
    assert "hello-ghost" in mgr.output(task_id)
    assert mgr.stop(task_id).startswith("stopped") or mgr.status(task_id)["running"] is False
    assert "no such task" in mgr.output("bogus")


def test_run_shell_background_mode(tmp_path):
    from ghostshell.tools import make_dispatcher
    s = make_settings(tmp_path)
    d = make_dispatcher(s, lambda a, b: True)
    result = d["run_shell"]({"command": "echo hi", "background": True})
    assert "background task started" in result
    task_id = result.split(":")[1].split()[0]
    assert "id" in json.loads(d["task_status"]({"task_id": task_id}))
    d["task_stop"]({"task_id": task_id})


# -- repo map ------------------------------------------------------------------

def test_repo_map(tmp_path):
    from ghostshell.repomap import build_repo_map, init_memory_skeleton
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def main():\n    pass\n\nclass Foo:\n    pass\n")
    (tmp_path / "README.md").write_text("# hi")
    text = build_repo_map(tmp_path)
    assert "src/" in text and "app.py" in text and "main" in text and "Foo" in text
    skeleton = init_memory_skeleton(tmp_path, text)
    assert "GHOSTSHELL.md" in skeleton and "Commands" in skeleton


def test_repo_map_tool(tmp_path):
    from ghostshell.tools import make_dispatcher
    s = make_settings(tmp_path)
    (tmp_path / "x.py").write_text("def hi():\n    pass\n")
    d = make_dispatcher(s, lambda a, b: True)
    assert "x.py" in d["repo_map"]({})


# -- web tools -----------------------------------------------------------------

def test_strip_html():
    from ghostshell.webutils import strip_html
    assert "Hello" in strip_html("<script>bad()</script><p>Hello <b>world</b></p>")


def test_web_fetch_and_search_mocked(tmp_path, monkeypatch):
    from ghostshell import webutils

    class FakeResp:
        status_code = 200
        headers = {"content-type": "text/html"}
        text = '<a class="result__a" href="http://x.y">Title</a><span class="result__snippet">Snip</span>'

    def fake_get(url, **kwargs):
        return FakeResp()

    def fake_post(url, **kwargs):
        return FakeResp()

    monkeypatch.setattr(webutils.requests, "get", fake_get)
    monkeypatch.setattr(webutils.requests, "post", fake_post)
    assert "Hello" not in webutils.web_fetch("http://example.com")  # no Hello in fake page
    assert "HTTP 200" in webutils.web_fetch("http://example.com")
    results = webutils.web_search("query")
    assert "http://x.y" in results


def test_web_tools_via_dispatcher(tmp_path, monkeypatch):
    from ghostshell import webutils
    from ghostshell.tools import make_dispatcher
    s = make_settings(tmp_path)

    class FakeResp:
        status_code = 200
        headers = {"content-type": "text/html"}
        text = "<p>Docs page</p>"

    monkeypatch.setattr(webutils.requests, "get", lambda url, **k: FakeResp())
    d = make_dispatcher(s, lambda a, b: True)
    assert "Docs page" in d["web_fetch"]({"url": "http://docs"})


# -- mission -------------------------------------------------------------------

def test_parse_mission_json():
    from ghostshell.mission import parse_mission_json
    objectives, constraints = parse_mission_json(
        '{"objectives": ["step one", "step two"], "constraints": ["stay safe"]}')
    assert objectives == ["step one", "step two"]
    assert constraints == ["stay safe"]
    objectives, _ = parse_mission_json("1. first\n2. second")
    assert "first" in objectives[0]


def test_mission_roundtrip_and_run(tmp_path):
    from ghostshell.agent import Agent
    from ghostshell.mission import Mission, run_mission
    from tests.test_agent import FakeClient, chunk_text

    s = make_settings(tmp_path)
    script = [[chunk_text("ok done")], [chunk_text("ok done")]]
    agent = Agent(settings=s, model="test/model")
    agent._client = FakeClient(script)
    agent._dispatcher = {"read_file": lambda a: "content"}

    mission = Mission(goal="write tests", objectives=["step A", "step B"],
                      constraints=["no destructive commands"])
    run_mission(agent, mission)
    assert mission.status == "done"
    assert mission.completed == [0, 1]
    restored = Mission.from_dict(mission.to_dict())
    assert restored.goal == "write tests" and len(restored.timeline) >= 4


def test_mission_max_steps(tmp_path):
    from ghostshell.agent import Agent
    from ghostshell.mission import Mission, run_mission
    from tests.test_agent import FakeClient, chunk_text

    s = make_settings(tmp_path)
    agent = Agent(settings=s, model="test/model")
    agent._client = FakeClient([[chunk_text("hmm")]] * 10)
    agent._dispatcher = {}
    mission = Mission(goal="endless", objectives=["a", "b", "c"])
    run_mission(agent, mission, max_steps=1)
    assert mission.status == "failed"
    assert "max_steps" in mission.error


# -- sub-agents ----------------------------------------------------------------

def test_load_builtin_agents(tmp_path):
    from ghostshell.subagents import load_agents
    s = make_settings(tmp_path)
    agents = load_agents(s)
    assert "general-purpose" in agents and "security-reviewer" in agents
    assert "record_finding" in agents["security-reviewer"]["tools"]


def test_custom_agent_md(tmp_path):
    from ghostshell.subagents import load_agents
    s = make_settings(tmp_path)
    agents_dir = tmp_path / ".ghostshell" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "db-expert.md").write_text(
        "---\ndescription: schema wizard\ntools: read_file, grep_codebase\n---\nYou know SQL.")
    agents = load_agents(s)
    assert "db-expert" in agents
    assert "You know SQL." in agents["db-expert"]["prompt"]


def test_run_subagent(tmp_path):
    from ghostshell.agent import Agent
    from ghostshell.subagents import run_subagent
    from tests.test_agent import FakeClient, chunk_text

    s = make_settings(tmp_path)
    parent = Agent(settings=s, model="test/model")
    parent._client = FakeClient([[chunk_text("subagent says hi")]])
    parent._dispatcher = {"echo": lambda a: "ok"}
    result = run_subagent(parent, "general-purpose", "say hi", "say the word hi")
    assert "subagent says hi" in result
    assert parent.drain_events()  # subagent_status events queued


def test_subagent_depth_limit(tmp_path):
    from ghostshell.agent import Agent
    from ghostshell.subagents import run_subagent
    s = make_settings(tmp_path)
    parent = Agent(settings=s, model="m")
    parent._subagent_depth = 1
    result = run_subagent(parent, "general-purpose", "nested", "nope")
    assert "ERROR" in result


# -- MCP -----------------------------------------------------------------------

def test_mcp_config_load(tmp_path):
    from ghostshell.mcp import load_mcp_config
    s = make_settings(tmp_path)
    assert load_mcp_config(s) == {}
    mcp_dir = tmp_path / ".ghostshell"
    mcp_dir.mkdir()
    (mcp_dir / "mcp.json").write_text(json.dumps(
        {"servers": {"fetch": {"command": "python", "args": ["-m", "mcp_fetch"]}}}))
    config = load_mcp_config(s)
    assert "fetch" in config and config["fetch"]["command"] == "python"


def test_mcp_schema_conversion():
    from ghostshell.mcp import _to_openai_schema
    schema = _to_openai_schema("fetch", {"name": "get_page", "description": "Fetch a page",
                                         "inputSchema": {"type": "object", "properties": {}}})
    assert schema["function"]["name"] == "mcp__fetch__get_page"
    assert "[fetch]" in schema["function"]["description"]


# -- edit tool -----------------------------------------------------------------

def test_edit_file_success_and_errors(tmp_path):
    from ghostshell.tools import make_dispatcher
    s = make_settings(tmp_path)
    (tmp_path / "code.py").write_text("def a():\n    return 1\n")
    d = make_dispatcher(s, lambda a, b: True)
    out = d["edit_file"]({"path": "code.py", "old_string": "return 1", "new_string": "return 2"})
    assert "1 replacement" in out
    assert "return 2" in (tmp_path / "code.py").read_text()
    assert "not found" in d["edit_file"]({"path": "code.py", "old_string": "nope", "new_string": "x"})
    (tmp_path / "dup.txt").write_text("x x x")
    assert "appears 3 times" in d["edit_file"]({"path": "dup.txt", "old_string": "x", "new_string": "y"})
    out = d["edit_file"]({"path": "dup.txt", "old_string": "x", "new_string": "y", "replace_all": True})
    assert (tmp_path / "dup.txt").read_text() == "y y y"


# -- agent events + images + usage --------------------------------------------

def test_agent_event_queue():
    from ghostshell.agent import Agent
    agent = Agent(settings=Settings(), model="m")
    agent.emit_event("mission_update", {"status": "running"})
    agent.emit_event("finding_recorded", {"id": 1})
    events = agent.drain_events()
    assert len(events) == 2 and events[0]["kind"] == "mission_update"
    assert agent.drain_events() == []


def test_agent_image_attachment(tmp_path):
    from tests.test_agent import FakeClient, chunk_text, make_agent

    client = FakeClient([[chunk_text("I see it")]])
    agent = make_agent(tmp_path, client)
    agent._pending_images.append({"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}})
    captured = []

    class SpyClient(FakeClient):
        def _create(self, **kwargs):
            captured.append(kwargs["messages"])
            return super()._create(**kwargs)

    agent._client = SpyClient(client.script)
    agent.run_turn("what is in the image?")
    last_user = [m for m in captured[0] if m["role"] == "user"][-1]
    assert isinstance(last_user["content"], list)
    assert last_user["content"][0]["type"] == "text"
    assert last_user["content"][1]["type"] == "image_url"
    assert agent._pending_images == []


def test_usage_cost_estimate():
    from ghostshell.agent import Usage
    u = Usage(input_tokens=1_000_000, output_tokens=1_000_000)
    assert abs(u.estimated_cost_usd() - 0.90) < 1e-9


# -- web endpoints (new) --------------------------------------------------------

def test_web_api_state_and_extras():
    from fastapi.testclient import TestClient

    from ghostshell.web import server
    client = TestClient(server.app)
    assert client.get("/api/state").status_code == 200
    body = client.get("/api/state").json()
    assert "todos" in body and "usage" in body and "permission_mode" in body
    assert client.get("/api/skills").json() == {"skills": []}
    assert client.get("/api/agents").json()["agents"]
    assert client.get("/api/mcp").json() == {"servers": []}
    assert client.get("/api/usage").status_code == 200
    assert client.get("/api/checkpoints").status_code == 200
    assert client.get("/api/report").status_code == 200
    assert client.get("/api/repomap").status_code == 200
    assert client.get("/api/hooks").status_code == 200


def test_web_api_file_endpoint(tmp_path):
    from fastapi.testclient import TestClient

    from ghostshell.web import server
    server._AGENTS.clear()  # agents cache their workspace; force a fresh one
    server._SETTINGS.resolve_workspace(str(tmp_path))
    (tmp_path / "hello.txt").write_text("hi there")
    client = TestClient(server.app)
    resp = client.get("/api/file", params={"path": "hello.txt"})
    assert resp.status_code == 200 and resp.json()["content"] == "hi there"
    assert client.get("/api/file", params={"path": "../../etc/passwd"}).status_code == 400
