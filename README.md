# GhostShell

```
[ >_ ]
```

**GhostShell** is an AI agent for authorized security testing and software
development, powered by NVIDIA NIM models. It runs in your terminal and in a
**Mac-style web UI**, works directly on your codebase with sandboxed
tools, and keeps a persistent project memory (`GHOSTSHELL.md`).

v0.6.0 is the "everything" release: the full Claude Code-style extensibility
stack (permissions, hooks, skills, sub-agents, MCP, plugins, custom
commands), undo via file checkpoints, and autonomous **mission mode** inspired
by Devin and Decepticon's OPPLAN pattern. v0.6.1 reshapes the web UI into a
frosted-glass Mac-style console: one fixed window, floating tool panels,
Spotlight, and light/dark Apple-gray themes.

---

## Install

```bash
pip install -e ".[dev,web]"       # from a clone
# or, once published:
pip install "ghostshell[web]"

export NVIDIA_API_KEY="nvapi-..."   # free key: https://build.nvidia.com

ghostshell                          # terminal app
ghostshell-web                      # Mac-style web UI at http://127.0.0.1:8000
```

Pure Python. The only extras you need for the web UI are FastAPI/uvicorn
(`[web]`); MCP servers, skills, hooks and plugins are all optional config.

---

## What it can do

### Talk to your code
- 25 built-in tools: read/write/edit files (exact-string `edit_file`, like
  Claude Code), glob + regex search, repo map (tree + def/class signatures
  for instant orientation), run shell commands (foreground or background
  tasks), git status/diff/commit, run tests, HTTP requests, web fetch + web
  search, image reading for vision models, and more.
- Every file change is **checkpointed** automatically — `/rewind` undoes the
  last change.
- The workspace is a hard sandbox: path traversal is blocked, catastrophic
  shell patterns are refused outright, and every action lands in an audit
  log (`.ghostshell.log`).

### Plan, then execute — or let it run autonomously
- `/plan <goal>` drafts a numbered task plan you approve step by step.
- `/mission <goal>` (the OPPLAN pattern) drafts a structured mission —
  objectives + constraints — for an autonomous run. `/mission approve`
  starts it: the agent works objective by objective, verifies its work,
  retries failures once, checkpoints as it goes, and streams a live
  timeline. `/autonomous <goal>` drafts + runs in one shot. Abort any time
  with Ctrl+C or the Abort button.
- Specialist **sub-agents** (`task` tool) run big searches and reviews in
  their own context window: built-in `general-purpose`, `code-reviewer`,
  `security-reviewer` — or define your own in `.ghostshell/agents/*.md`.

### Remember and extend
- `GHOSTSHELL.md` is persistent project memory, read every session.
  `/init` scans an unfamiliar project and writes the first draft.
- **Skills** (`.ghostshell/skills/<name>/SKILL.md`): only the name +
  description go into the prompt; the body loads on demand via `read_skill`.
- **Custom slash commands** (`.ghostshell/commands/*.md`): project macros
  with `$ARGUMENTS` substitution.
- **Hooks** (`.ghostshell/settings.json`): shell commands fired on
  `session_start`, `pre_tool`, `post_tool`, `session_end`. Exit code 2 on a
  pre_tool hook blocks the tool call.
- **Plugins** (`.ghostshell/plugins/*.py` or bundles with `skills/`):
  drop-in extra tools.
- **MCP** (`.ghostshell/mcp.json`): connect any Model Context Protocol
  stdio server; its tools appear as `mcp__<server>__<tool>`.

### Safety model
- **Permission modes**: `default` (ask before anything mutating),
  `acceptEdits`, `plan` (read-only), `yolo`. Switch with `/permissions` or
  the web Settings window.
- **Per-tool rules**: `{"permissions": {"run_shell": "deny"}}` in settings.
- In the web UI, permission requests pop up as a dialog — Approve or Deny
  in the browser while the agent waits.
- `scope.yaml` still flags out-of-scope network targets before approval.

---

## The Mac-style web UI

`ghostshell-web` serves a single-file vanilla-JS UI with a macOS
frosted-glass look — one fixed window plus floating tool panels:

- **Main window**: traffic lights (clear chat / collapse / zoom), model +
  permission-mode chips, live token counter, and a Light/Dark segmented
  theme control (persisted per browser).
- **Sidebar**: one-click new-session button, Chat, and launchers for the
  tool panels with open-state indicators and a live connection dot.
- **Floating panels** — Terminal, Files, Repo Map, Todos, Mission,
  Findings, Memory, Sessions, Usage, Settings — draggable, collapsible
  and zoomable, each with its own traffic lights, cascading diagonally
  like real macOS windows; on small screens they become full-screen
  sheets.
- **Chat** with streaming, collapsible tool blocks, thinking display,
  slash-command autocomplete, queued messages while the agent works, and
  a STOP button that actually interrupts.
- **Terminal** panel: live feed of every tool call and result, buffered
  while closed. **Files**: tree + preview + upload. **Mission**: OPPLAN
  viewer with objective progress and timeline. **Findings**:
  severity-tagged evidence list. **Settings**: iOS-style pill switches,
  a segmented permission-mode picker, and a skills/agents/MCP/plugins/
  hooks overview.
- **Spotlight** (Cmd+K / Ctrl+K): search panels, commands and files.
- Frosted-glass toasts, permission dialogs, and light/dark Apple-gray
  themes. No build step, no npm — it's one HTML file.

---

## Commands

| Command | What it does |
| --- | --- |
| `/plan <goal>` | draft a numbered task plan |
| `/todos`, `/done <n>` | show plan / mark item done |
| `/init` | scan the workspace and bootstrap GHOSTSHELL.md |
| `/memory`, `/memory edit` | show / edit project memory |
| `/mission <goal>` | draft a mission (objectives + constraints) |
| `/mission show/approve/abort` | inspect / start / stop the mission |
| `/autonomous <goal>` | draft + approve + run in one shot |
| `/permissions [mode/tool]` | permission modes and per-tool rules |
| `/hooks` | list lifecycle hooks |
| `/skills [name]` | list skills / show one |
| `/agents` | list specialist sub-agents |
| `/mcp` | MCP servers + tools |
| `/plugins` | loaded plugins |
| `/rewind`, `/checkpoints` | undo last file change / list snapshots |
| `/findings`, `/report` | recorded findings / markdown report |
| `/review` | review uncommitted git diff |
| `/security-review` | defensive security review via sub-agent |
| `/compact` | compact the conversation context |
| `/cost`, `/usage` | token + cost accounting |
| `/status`, `/doctor` | session status / health check |
| `/models`, `/model <id>`, `/tier <id> free/paid` | model catalog + tags |
| `/think` | toggle extended thinking |
| `/export`, `/save`, `/load`, `/sessions` | conversation export + save/load |
| `/auto on/off`, `/workspace`, `/scope`, `/whoami`, `/clear`, `/help`, `/exit` | session management |

Custom commands from `.ghostshell/commands/` appear automatically.

---

## Configuration files

| Path | Purpose |
| --- | --- |
| `~/.ghostshell/config.json` | profile: API key, display name, default model |
| `~/.ghostshell/settings.json` | user-level hooks + permission rules |
| `<workspace>/.ghostshell/settings.json` | project hooks/permissions (wins) |
| `<workspace>/.ghostshell/mcp.json` | MCP servers: `{"servers": {name: {command, args}}}` |
| `<workspace>/.ghostshell/agents/*.md` | custom sub-agents |
| `<workspace>/.ghostshell/skills/<name>/SKILL.md` | skills |
| `<workspace>/.ghostshell/commands/*.md` | custom slash commands |
| `<workspace>/.ghostshell/plugins/*.py` | plugin tools |
| `<workspace>/GHOSTSHELL.md` | project memory |
| `<workspace>/scope.yaml` | authorized network targets (advisory) |
| `~/.ghostshell/checkpoints/` | file snapshots powering `/rewind` |

### Hook example

```json
{"hooks": {
  "pre_tool": [
    {"matcher": "write_file|run_shell", "type": "command",
     "command": "python ci/guard.py"}
  ]
}}
```

`guard.py` reads `{"event": "pre_tool", "tool": ..., "args": ...}` on stdin;
exit `2` blocks the tool call and its stderr goes back to the model.

### Custom agent example

```markdown
---
description: Use for anything involving the database schema
tools: read_file, grep_codebase, repo_map
---
You are the database specialist. Find the relevant migrations first...
```

---

## Claude Code feature parity

| Claude Code feature | GhostShell equivalent |
| --- | --- |
| CLAUDE.md memory | `GHOSTSHELL.md` + `/memory` + `/init` |
| Plan mode | `/plan` + `plan` permission mode |
| Extended thinking | `/think` |
| Task tool + subagents | `task` tool + `.ghostshell/agents/` |
| Skills (SKILL.md, progressive disclosure) | `skills.py` + `read_skill` |
| Hooks (PreToolUse/PostToolUse/SessionStart) | `hooks.py` (exit code 2 blocks) |
| Permissions (modes + rules) | `permissions.py` + `/permissions` |
| MCP support | `mcp.py` (stdio JSON-RPC) |
| Plugins | `.ghostshell/plugins/` (+ skills bundles) |
| Custom slash commands | `.ghostshell/commands/*.md` |
| Checkpointing / rewind | `checkpoint.py` + `/rewind` |
| Background bash | `run_shell background=true` + `task_*` tools |
| /init, /cost, /compact, /review, /status, /doctor, /export | all present |
| Web search / fetch | `web_search` / `web_fetch` tools |
| Image input (vision models) | `read_image` tool |
| Auto context compaction | message-count + token-threshold compaction |
| Model switching + tiers | `/model`, `/tier`, live NIM catalog |

## Autonomous-agent patterns

| Pattern | GhostShell equivalent |
| --- | --- |
| Devin: plan → execute → verify loop | `run_mission` with retries + verification prompts |
| Decepticon: OPPLAN with guided draft + approval | `Mission` object + `/mission approve` |
| Decepticon: specialist sub-agents you watch live | sub-agent events streamed to the web UI |
| Decepticon: findings + evidence + report | `findings.py` + `/findings` + `/report` |
| Decepticon: runtime scope enforcement | sandbox + `scope.yaml` + permission gate |

---

## Development

```bash
pip install -e ".[dev,web]"
pytest -q          # 64 tests
ruff check src tests
```

MIT License. See [CONTRIBUTING.md](CONTRIBUTING.md).
