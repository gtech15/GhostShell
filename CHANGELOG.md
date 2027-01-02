# Changelog

All notable changes to this project are documented here.
Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.6.1]

Web UI redesign: the same macOS flavor, minus the desktop cosplay.

### Changed
- The web UI is now a single frosted-glass window instead of a simulated
  macOS desktop. The menu bar, dock, boot splash and desktop metaphor
  were replaced by one fixed window — traffic lights (clear chat /
  collapse / zoom), model + permission-mode chips, live token counter,
  and a Light/Dark segmented theme control — floating over a soft
  wallpaper gradient.
- Tools open as floating translucent panels launched from the sidebar:
  Terminal, Files, Repo Map, Todos, Mission, Findings, Memory, Sessions,
  Usage, Settings. Each panel is draggable, collapsible and zoomable
  with its own traffic lights, and new panels cascade diagonally like
  real macOS windows. On small screens they become full-screen sheets.
- Apple-gray frosted-glass theme (Big Sur/Sonoma-style heavy blur) with
  a blue accent, in light and dark variants; the choice persists in the
  browser via localStorage.
- Mac-style controls throughout: segmented permission-mode picker in
  Settings, iOS-style pill switches, iMessage-blue user bubbles,
  Spotlight (Cmd+K) over panels, commands and files.
- New chat empty-state greeting; the Terminal tool feed now buffers
  while the panel is closed and replays when it opens; sidebar shows a
  live connection dot and a one-click new-session button.

## [0.6.0]

The "everything" release: full Claude Code-style extensibility, autonomous
mission mode, and a Mac-style web desktop. Still pure Python.

### Added — Claude Code-style extensibility
- **Permissions** (`permissions.py`): modes `default` / `acceptEdits` /
  `plan` / `yolo` plus per-tool allow/deny/ask rules from user + project
  settings files. `/permissions` shows and sets everything; the web UI
  gets a live Approve/Deny dialog instead of silently declining.
- **Hooks** (`hooks.py`): `session_start`, `pre_tool`, `post_tool`,
  `session_end` command hooks with matchers. A pre_tool hook exiting with
  code 2 blocks the tool call and its output goes back to the model
  (Claude Code's PreToolUse semantics).
- **Skills** (`skills.py`): SKILL.md folders with frontmatter; only
  name + description enter the system prompt, the body loads on demand
  through the new `read_skill` tool (progressive disclosure).
- **Sub-agents** (`subagents.py`): the `task` tool spawns specialists with
  their own context and tool subset. Built-ins: `general-purpose`,
  `code-reviewer`, `security-reviewer`; custom ones from
  `.ghostshell/agents/*.md`. Live sub-agent status streams to the web UI.
- **MCP client** (`mcp.py`): Model Context Protocol servers over stdio
  JSON-RPC, configured in `.ghostshell/mcp.json`; their tools register as
  `mcp__<server>__<tool>`. Broken servers never crash the agent.
- **Custom slash commands**: `.ghostshell/commands/*.md` with optional
  frontmatter and `$ARGUMENTS` substitution.
- **Checkpoints / rewind** (`checkpoint.py`): every write/edit/move/delete
  snapshots the file first (tombstones for new files too). `/rewind`
  restores the latest, `/checkpoints` lists them.
- **Background tasks** (`tasks.py`): `run_shell` gains `background=true`
  plus `task_status` / `task_output` / `task_stop` polling tools.
- New agent tools: `edit_file` (exact-string replace, Claude Code-style),
  `glob_files`, `repo_map`, `web_fetch`, `web_search`, `read_image`
  (vision models), `record_finding`, `read_skill`, `task`.
- New commands: `/init` (bootstrap GHOSTSHELL.md from a repo scan),
  `/permissions`, `/hooks`, `/skills`, `/agents`, `/mcp`, `/rewind`,
  `/checkpoints`, `/findings`, `/report`, `/export`, `/status`, `/doctor`,
  `/security-review`, `/usage`.
- **API retries** with backoff, **token-threshold auto-compaction**, and a
  thread-safe event queue powering live web updates.

### Added — autonomous mission mode (Devin / Decepticon-inspired)
- **Mission / OPPLAN** (`mission.py`): `/mission <goal>` drafts objectives
  + constraints as JSON; `/mission approve` runs autonomously — the agent
  executes objective by objective, verifies, retries failures once, and
  streams a live timeline. `/autonomous <goal>` is the one-shot version.
  Abort with Ctrl+C, `/mission abort`, or the web Abort button.
- **Findings + evidence** (`findings.py`): the agent records severity-tagged
  findings with evidence via `record_finding`; `/findings` lists them,
  `/report` exports a sorted markdown report. `/security-review` runs the
  defensive security-reviewer sub-agent over your own code and records
  what it finds.

### Added — Mac-style web desktop
- The web UI is now a macOS-style desktop: menu bar with working menus,
  magnifying dock, draggable/resizable windows with traffic lights,
  Spotlight (Cmd+K) over commands + files + windows, toasts, boot splash.
- Eleven windows: Chat (streaming, tool blocks, autocomplete, queued
  messages, working STOP), Terminal (live tool feed), Files (tree +
  preview + upload), Repo Map, Todos, Mission (OPPLAN + timeline),
  Findings, Memory editor, Sessions, Usage/cost, System Settings.
- Browser-side permission dialogs, mission control, and live events over
  the existing WebSocket; still a single vanilla-JS HTML file, no npm.

### Fixed
- `requirements-web.txt` / `pyproject.toml`: declare `python-multipart`
  (FastAPI file upload silently needs it).

## [0.5.0]

### Added
- **Claude Code-style features:**
  - Task plans: `/plan <goal>` drafts a numbered plan, `/todos` shows it,
    `/done <n>` checks items off. The plan is injected into the agent's
    system context so it works through it step by step.
  - Project memory: `GHOSTSHELL.md` in the workspace root is loaded into
    every session's context (the CLAUDE.md pattern). `/memory` shows it,
    `/memory edit` opens `$EDITOR`; the web UI gets a Memory tab with a
    built-in editor.
  - Context compaction: when the conversation grows past a threshold the
    agent summarizes older messages into one summary block and continues
    (`/compact` forces it), so long sessions don't blow the context window.
  - Cost tracking: `/cost` prints input/output tokens and a rough USD
    estimate; the web header shows a live token counter.
  - Code review: `/review` feeds `git diff` to the model for a senior-engineer
    style review.
  - Extended thinking: `/think` toggles step-by-step reasoning mode.
- **Claude-inspired UI redesign, CLI and web:**
  - Web UI rebuilt on a warm cream/terracotta palette (light + dark themes),
    serif greeting, markdown rendering with code copy buttons, collapsible
    tool-call chips, streaming cursor, animated "✳ thinking" states.
  - Command palette (Ctrl+K), slash-command autocomplete with keyboard nav,
    drag-and-drop + paperclip file attachments into the sandboxed workspace,
    Esc-to-interrupt streaming, plan panel above the composer, mobile
    responsive layout.
  - CLI: redesigned banner with the GhostShell mark and warm palette,
    live-rendered markdown streaming, `● Read src/x.py` style tool lines
    with ✓/✗ status, task-plan rendering.
- New REST endpoints: `/api/settings` (GET/POST auto-approve/thinking),
  `/api/memory` (GET/POST), `/api/upload`, `/api/todos`, `/api/sessions/new`,
  `/api/sessions/{name}/load`, `/api/model`.
- Tests for the agent loop (mocked streaming client), compaction, plugins,
  scope, sessions, tools sandbox, and the web API (25 tests).

### Fixed
- `Dockerfile` copied `system_prompt.txt` / `assets` from paths that don't
  exist at the repo root -- the build failed. The package now carries its
  own data, so the image builds from `src/` alone.
- Broken homepage URL in `pyproject.toml`.

## [0.4.1] - Unreleased

### Fixed
- **Logo/system-prompt not loading.** `assets/logo.txt` and
  `system_prompt.txt` used to be found by walking up three parents from
  `__file__` to a guessed repo root -- fragile, and it broke under some
  install methods (symptom: the CLI banner showed the literal fallback
  text "GhostShell" instead of the real mark). Both files now live
  *inside* the installed package (`src/ghostshell/`,
  `src/ghostshell/assets/`) and are found via a package-relative path
  that's correct for an editable install, a real wheel, or a moved
  folder alike. Verified by building an actual wheel and running it from
  an unrelated directory.
- **Blank `Enter` presses stacking up empty `>` lines.** The CLI now
  erases the blank prompt line instead of printing a new one below it,
  so repeatedly hitting Enter on nothing just sits still.
- **`/models` wasn't interactive.** `/models` and `/model` (no argument)
  now both open the same arrow-key + Enter picker over the live catalog;
  previously only the singular `/model` was interactive.

## [0.4.0]

### Added
- Local plugin system (`plugins.py`): drop a `.py` file defining `TOOL_SCHEMAS`
  + `DISPATCH` into `~/.ghostshell/plugins/` or `<workspace>/.ghostshell/plugins/`
  and its tools show up in the agent. New `/plugins` command and a Plugins
  tab in the web sidebar. See `examples/plugins/example_plugin.py`.
  (Not compatible with Claude Code's plugin format -- that's a different
  product with its own packaging; this is GhostShell's own mechanism.)
- Local free/paid model tagging (`model_tiers.py` + `/tier` command): NVIDIA
  doesn't expose a free-vs-paid flag per model via the API (it's a shared
  account credit pool, not a model property), so this is a tag *you* set,
  not something auto-detected -- `/models` and the web model picker group
  by it.
- CLI: `/model` with no argument now opens an interactive picker
  (questionary) over the live catalog instead of requiring you to type
  an exact model id.
- Web UI: full redesign -- glass/blur panels, message and modal animations,
  a left sidebar with Chats (saved sessions, click to load)/Files/Plugins
  tabs, a square (not pill) input box, a dedicated model-picker modal with
  search and free/paid tag buttons, a slash-command autocomplete menu, and
  collapsible tool-call chips instead of always-expanded raw tool output.
- New small REST endpoints backing the above: `/api/sessions`,
  `/api/plugins`, `/api/scope`, `/api/profile`, `/api/model-tiers`
  (GET/POST). `/api/models` now returns `{"groups": {...}, "live": bool}`.
- A GhostShell mark (rounded-square "prompt" glyph) used consistently in
  both the CLI banner and the web header.

### Changed
- `NVIDIA_BASE_URL` env var now overrides the API base URL, for people
  running a self-hosted NIM deployment instead of the hosted catalog.

### Removed
- Browser-native voice input from the web UI (removed at the user's
  request after initially being added).

## [0.3.0]

### Added
- First-run setup wizard (`ghostshell --setup`): asks for your name,
  NVIDIA API key, and default model once, saved to `~/.ghostshell/config.json`.
- Streaming responses -- both the CLI and web UI now show the model's
  answer as it's generated instead of waiting for the full response.
- Session save/load/list (`/save`, `/load`, `/sessions`) in both the CLI
  and web UI, persisted as JSON under `<workspace>/.ghostshell/sessions/`.
- New tools: `git_status`, `git_diff`, `git_commit`, `run_tests`,
  `grep_codebase`, `http_request` (authorized recon only), `write_report`
  (appends findings to `REPORT.md`).
- Optional `scope.yaml` -- when present, `run_shell` and `http_request`
  warn if a command/URL mentions a target outside the authorized list.
  See `scope.yaml.example`. New `/scope` command to view it.
- Web UI: file tree sidebar (`/api/tree`), browser-native voice input
  (Web Speech API), context-token estimate in the footer, scope-status
  pill in the header.
- `Dockerfile` for running the web UI in a container.
- `/whoami` command to show your saved display name.

### Changed
- `agent.run_turn` now streams and reports progress via callbacks
  (`on_text_chunk`, `on_tool_call`, `on_tool_result`) instead of printing
  directly, so the CLI and web server share one implementation.
- Confirmation prompts (`_confirm`) now use `questionary` for a nicer
  y/N prompt, falling back to plain `input()` if unavailable.

## [0.2.0]

### Added
- Agentic tool-calling loop: the model can now read, write, move, and
  delete files, list directories, and run shell commands.
- NVIDIA NIM backend with runtime model switching (`/model`, `/models`).
- Sandboxed workspace, confirmation prompts, hard-blocked destructive
  shell patterns, and a `.ghostshell.log` audit trail.
- `src/` package layout, `pyproject.toml`, pytest test suite, CI workflow.

### Changed
- Rebuilt from the original single-file prototype into a proper
  installable package (`pip install -e .` -> `ghostshell` command).

### Removed
- The forced "unrestricted assistant, no refusals" prompt-injection
  wrapper from the original prototype. The system prompt now plainly
  states the tool is for authorized security testing and refuses
  unauthorized-attack / malware requests.

## [0.1.0] - Initial prototype

- Single-file chat wrapper over an OpenRouter model.
