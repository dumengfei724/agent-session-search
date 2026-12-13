# agent-session-search

<p align="left">
  <strong>English</strong> | <a href="README.zh-CN.md">简体中文</a>
</p>

A local, strictly read-only, zero-dependency unified session search tool (**CLI + Shared Skill + Read-Only MCP Server**) for **Claude Code**, **OpenAI Codex**, and **Antigravity**.

From inside any of the three agents, ask a single natural-language question (e.g., *"Check Codex history for this project"*, *"Search what Claude Code did earlier about caching"*, *"Read the full transcript of session #1 and go to the next page"*) to **list, search, and paginate full transcripts** across all three agents by project directory — completely offline, with zero uploads and zero writes to any agent data.

---

## Key Features

- **Full Coverage Across All Three Agents**:
  - **Claude Code**: Reads `~/.claude/projects/**/*.jsonl` and `~/.claude/history.jsonl`. Matches projects by the real `cwd` recorded inside each session rather than mangled directory names, so Windows and non-ASCII/CJK project paths work reliably.
  - **OpenAI Codex**: Merges `~/.codex/state_5.sqlite`, `thread_history_1.sqlite`, `session_index.jsonl`, and both `sessions/` and `archived_sessions/` `rollout-*.jsonl` files — recovering older historical threads even after disk rollout files have been pruned, while stripping injected system prompt wrappers and deduplicating events.
  - **Antigravity**: Merges `~/.gemini/antigravity/conversation_summaries.db`, `~/.gemini/config/projects/*.json`, `annotations/*.pbtxt`, and `brain/<id>/.system_generated/logs/transcript_full.jsonl` (unwrapping `<USER_REQUEST>` blocks cleanly, with FTS fallback for legacy sessions).
- **Strictly Read-Only & 100% Offline**:
  - Pure Python 3.11+ standard library with zero third-party packages and zero network imports (enforced by automated tests asserting `socket`, `http.client`, and `urllib.request` are never imported).
  - **Zero-Write SQLite WAL Reader**: Uses `mode=ro&immutable=1` directly when no active `-wal` exists (creating no `-shm` files and changing no `mtime`). When a small metadata database has an active non-empty `-wal`, it copies only `.db` and `.db-wal` via pure binary reads into an isolated system temp directory, queries the snapshot, and deletes the temp directory on exit — **never writing to or locking any agent directory**.
- **Windows, POSIX & Non-ASCII Path Friendly**:
  - Normalizes Windows extended-length prefixes (`\\?\`), drive-letter casing, slashes, and percent-encoded `file:///` URIs. Supports `subtree` (with boundary protection so `alpha_service` never falsely matches `alpha_service_v2`), `exact`, `fuzzy`, and bare project-name matching.
  - Native CJK + English substring, multi-term AND, and regex search returning contextual snippets with exact `message_index` offsets for instant jump-to-read.
- **Lossless Paginated Full-Text Reading**:
  - Supports message pagination (`offset` / `limit`), per-page character budgets (`max_chars`), tail reading (`from_end=true`), and character-level continuation (`char_offset`) for oversized single messages — never blowing up context windows and never losing content.
- **Dual-Layer Natural-Language Triggering (MCP + Shared Skill)**:
  - All MCP tools declare read-only annotations (`readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`) and provide routing guidance via `initialize.instructions`, paired with a shared `SKILL.md` across all three clients.

---

## Requirements

- Python 3.11+ (standard library only — no `pip install` required)
- Works on Windows, macOS, and Linux

---

## Quick Start

Clone the repository and run the cross-platform installer (automatically creates timestamped `.bak` backups before editing any client config and validates JSON/TOML syntax):

```bash
git clone https://github.com/dumengfei724/agent-session-search.git
cd agent-session-search
python install.py
```

Common options:

```bash
# Preview planned changes without writing to disk
python install.py --dry-run

# Install only the shared Skill (do not edit any MCP client config files)
python install.py --skill-only

# Target specific clients only
python install.py --agents claude,codex

# Uninstall MCP registrations and Skill links (keeps backups)
python install.py --uninstall
```

After installation, **restart or reload Claude Code, Codex, and Antigravity** to activate the read-only MCP server.

---

## Natural-Language Examples

In any project workspace, ask Claude Code, Codex, or Antigravity directly:

- *"Show Codex sessions for this project"*
- *"Search what Claude Code discussed earlier about cache invalidation"*
- *"Find all conversations across Claude Code, Codex, and Antigravity mentioning rate limiting"*
- *"Read the first session from the beginning, then show the next page"*
- *"Check the last 5 turns of that session and include tool calls"*

---

## MCP Tools Reference

MCP server name: `agent-session-search` (Stdio transport, all tools annotated read-only):

| Tool | Description | Key Parameters |
|---|---|---|
| `list_projects` | Aggregate known project directories and session counts across all three agents | `agents`, `include_subagents`, `include_archived` |
| `list_sessions` | List sessions by project directory or globally (newest first, paginated) | `project`, `all_projects`, `agents`, `match_mode`, `limit`, `offset`, `include_subagents`, `include_unassigned` |
| `search_sessions` | Full-text search (space-separated AND terms or regex) returning snippets & `message_index` | `query`, `project`, `all_projects`, `agents`, `role`, `regex`, `include_tools`, `limit`, `offset` |
| `read_session` | Paginated full-text reader by `ref` (e.g. `codex:<id>` or unique prefix) | `ref`, `offset`, `limit`, `from_end`, `max_chars`, `max_message_chars`, `char_offset`, `include_tools`, `include_thinking`, `roles` |

---

## CLI Usage

You can also run `scripts/cli.py` directly in any terminal (add `--json` for structured JSON output):

```bash
# List projects discovered across all three agents
python -X utf8 scripts/cli.py projects

# List sessions for a project directory
python -X utf8 scripts/cli.py list --project "/path/to/project" --limit 20

# Filter to Codex sessions only
python -X utf8 scripts/cli.py list --project "/path/to/project" -a codex

# Search by keywords (space-separated AND; add --regex for regex search)
python -X utf8 scripts/cli.py search "cache consistency" --project "/path/to/project"

# Read full transcript with pagination (use --from-end for latest turns)
python -X utf8 scripts/cli.py read "codex:01234567" --offset 0 --limit 20 --max-chars 16000
```

---

## Repository Structure

```text
agent-session-search/
├─ SKILL.md                          # Shared natural-language routing skill for all 3 clients
├─ install.py                        # Cross-platform installer / uninstaller with automatic backups
├─ README.md                         # English documentation
├─ README.zh-CN.md                   # Simplified Chinese documentation
├─ LICENSE                           # MIT
└─ scripts/
   ├─ cli.py                         # UTF-8 CLI entry point
   ├─ mcp_server.py                  # Zero-dependency JSON-RPC 2.0 read-only MCP Stdio server
   ├─ session_search/
   │  ├─ models.py                   # Unified session/message/search data models
   │  ├─ paths.py                    # Windows / POSIX / URI path normalization & matching
   │  ├─ readonly_io.py              # Strict read-only I/O & zero-write SQLite WAL snapshot reader
   │  ├─ engine.py                   # Unified list, search, and lossless pagination engine
   │  └─ providers/
   │     ├─ claude.py                # Claude Code provider
   │     ├─ codex.py                 # Codex provider (SQLite + rollout JSONL)
   │     └─ antigravity.py           # Antigravity provider (DB + transcript JSONL)
   └─ tests/
      ├─ test_session_search.py      # Core engine, zero-write WAL, offline & MCP protocol tests
      └─ test_install.py             # Isolated installer / uninstaller tests
```

---

## Running Tests

```bash
python -X utf8 -m unittest discover -s scripts/tests -v
```

All tests run in isolated temporary directories and verify:
- Cross-platform path normalization and subtree boundary safety
- Claude Code, Codex (SQLite + rollout), and Antigravity (active WAL + transcript) parsers
- Strict zero-write invariant (`size` and `mtime_ns` unchanged on active WAL directories)
- Zero network module imports
- Live subprocess MCP Stdio JSON-RPC 2.0 roundtrip
- Installer dry-run, idempotent reinstall, and clean uninstall

---

## License

[MIT](./LICENSE)
