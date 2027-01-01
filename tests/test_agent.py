"""Tests for the agent loop (mocked client), system prompt, commands, plugins."""


from ghostshell.agent import Agent, estimate_tokens
from ghostshell.config import Settings
from ghostshell.system_prompt import build_system_prompt


class FakeMessage:
    def __init__(self, content=None, tool_calls=None, reasoning=None):
        self.content = content
        self.tool_calls = tool_calls
        self.reasoning_content = reasoning
        self.reasoning = None


class FakeDelta:
    def __init__(self, content=None, tool_calls=None, reasoning=None):
        self.content = content
        self.tool_calls = tool_calls
        self.reasoning_content = reasoning
        self.reasoning = None


class FakeChoice:
    def __init__(self, delta):
        self.delta = delta


class FakeUsage:
    def __init__(self, prompt_tokens=0, completion_tokens=0):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens


class FakeChunk:
    def __init__(self, choices=None, usage=None):
        self.choices = choices or []
        self.usage = usage


class FakeClient:
    """Minimal OpenAI client stand-in that replays scripted responses.

    `script` is a list of responses; each response is a list of chunks.
    Each create() call consumes the next response.
    """

    def __init__(self, script):
        self.script = list(script)
        self.chat = type("Chat", (), {})()
        self.chat.completions = type("Completions", (), {})()
        self.chat.completions.create = self._create

    def _create(self, **kwargs):
        response = self.script.pop(0) if self.script else []
        return iter(response)


def chunk_text(text, usage=None):
    return FakeChunk([FakeChoice(FakeDelta(content=text))],
                     FakeUsage(usage[0], usage[1]) if usage else None)


def chunk_tool(index, call_id, name, args):
    from types import SimpleNamespace
    tc = SimpleNamespace(index=index, id=call_id,
                         function=SimpleNamespace(name=name, arguments=args))
    return FakeChunk([FakeChoice(FakeDelta(tool_calls=[tc]))])


def make_agent(tmp_path, client):
    s = Settings()
    s.resolve_workspace(str(tmp_path))
    agent = Agent(settings=s, model="test/model")
    agent._client = client
    agent._dispatcher = {"echo": lambda args: f"echo:{args.get('text', '')}"}
    return agent


def test_estimate_tokens():
    assert estimate_tokens("abcd") == 1


def test_simple_text_turn(tmp_path):
    client = FakeClient([[chunk_text("Hello", (10, 5)), chunk_text(" world")]])
    agent = make_agent(tmp_path, client)
    chunks = []
    final = agent.run_turn("hi", type("C", (), {
        "on_text_chunk": staticmethod(lambda c: chunks.append(c)),
        "on_tool_call": staticmethod(lambda n, a: None),
        "on_tool_result": staticmethod(lambda n, r: None),
        "on_status": staticmethod(lambda s: None),
        "on_thinking": staticmethod(lambda t: None),
    })())
    assert final == "Hello world"
    assert chunks == ["Hello", " world"]
    assert agent.usage.input_tokens == 10
    assert agent.usage.output_tokens == 5
    assert agent.history[0]["role"] == "user"
    assert agent.history[-1]["content"] == "Hello world"


def test_tool_call_roundtrip(tmp_path):
    script = [
        [chunk_tool(0, "call_1", "echo", '{"text": "ping"}')],
        [chunk_text("done")],
    ]
    agent = make_agent(tmp_path, FakeClient(script))
    calls, results = [], []
    cbs = type("C", (), {
        "on_text_chunk": staticmethod(lambda c: None),
        "on_tool_call": staticmethod(lambda n, a: calls.append((n, a))),
        "on_tool_result": staticmethod(lambda n, r: results.append((n, r))),
        "on_status": staticmethod(lambda s: None),
        "on_thinking": staticmethod(lambda t: None),
    })()
    final = agent.run_turn("use the tool", cbs)
    assert final == "done"
    assert calls == [("echo", {"text": "ping"})]
    assert results == [("echo", "echo:ping")]
    tool_msg = [m for m in agent.history if m["role"] == "tool"]
    assert tool_msg and tool_msg[0]["content"] == "echo:ping"


def test_system_prompt_includes_memory_and_todos():
    prompt = build_system_prompt(
        display_name="Tim", workspace="/tmp/ws",
        memory="Always use uv.", todos="[ ] step one",
        thinking=True,
    )
    assert "GhostShell" in prompt
    assert "Always use uv." in prompt
    assert "step one" in prompt
    assert "extended thinking" in prompt.lower()


def test_compaction(tmp_path):
    client = FakeClient([[chunk_text("summary text")]])
    agent = make_agent(tmp_path, client)
    agent.model = "test/model"
    for i in range(20):
        agent.history.append({"role": "user", "content": f"msg {i}"})
        agent.history.append({"role": "assistant", "content": f"reply {i}"})
    assert agent.estimate_history_messages() == 40
    done = agent.maybe_compact(force=True)
    assert done
    assert agent.history[0]["content"].startswith("[Earlier conversation, summarized]")
    assert agent.estimate_history_messages() <= 14


def test_todos():
    agent = Agent(settings=Settings(), model="m")
    agent.set_todos(["step 1", "step 2"])
    assert agent.mark_todo(0, True)
    assert agent.todos[0].done
    rendered = agent.render_todos()
    assert "[x] step 1" in rendered
    assert "[ ] step 2" in rendered
    assert not agent.mark_todo(9)


def test_plugin_loader(tmp_path):
    from ghostshell.config import Settings as S
    from ghostshell.plugins import load_plugins
    s = S()
    s.resolve_workspace(str(tmp_path))
    ws_plugins = tmp_path / ".ghostshell" / "plugins"
    ws_plugins.mkdir(parents=True)
    (ws_plugins / "p.py").write_text(
        "TOOL_SCHEMAS=[{'type':'function','function':{'name':'mytool','parameters':{}}}]\n"
        "DISPATCH={'mytool': lambda a: 'works'}\n")
    schemas, dispatch = load_plugins(s)
    assert any(sc["function"]["name"] == "mytool" for sc in schemas)
    assert dispatch["mytool"]({}) == "works"
    # broken plugin must not crash loading
    (ws_plugins / "bad.py").write_text("raise RuntimeError('boom')\n")
    schemas2, _ = load_plugins(s)
    assert any(sc["function"]["name"] == "mytool" for sc in schemas2)


def test_commands_help_entries_match():
    from ghostshell.commands import COMMANDS, HELP_ENTRIES
    assert len(COMMANDS) == len(HELP_ENTRIES)
    assert "/plan" in COMMANDS and "/cost" in COMMANDS and "/review" in COMMANDS


def test_web_api_health():
    from fastapi.testclient import TestClient

    from ghostshell.web.server import app
    client = TestClient(app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_web_api_models_offline_fallback(monkeypatch):
    from fastapi.testclient import TestClient

    from ghostshell.web import server
    monkeypatch.setattr(server, "fetch_live_models",
                        lambda *a, **k: (["meta/llama-3.3-70b-instruct"], False))
    client = TestClient(server.app)
    resp = client.get("/api/models")
    assert resp.status_code == 200
    data = resp.json()
    assert data["live"] is False
    assert "untagged" in data["groups"]
