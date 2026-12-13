---
name: agent-session-search
description: >-
  本地只读统一检索本机 Claude Code、Codex、Antigravity 三家 Agent 的历史会话，按项目目录支持列出、搜索和分页读全文；不联网、不上传、不修改任何 Agent 数据。
  触发词：看一下 Codex 的记录、查一下 Claude Code 之前怎么做的、看看 Antigravity 上次聊了什么、查看其他 Agent 历史、搜一下之前的对话、历史会话记录、翻下一页看全文、cross-agent session history。
---

# 统一 Agent 会话只读检索（Claude Code / Codex / Antigravity）

用于在不联网、不修改任何 Agent 原数据的前提下，从当前对话直接检索本机 **Claude Code、Codex、Antigravity** 三家的历史会话记录。

---

## 1. 先确定项目目录与 Agent 范围

- **默认按当前项目目录查询**：把当前工作区绝对路径传给 `project`（默认 `match_mode="subtree"`，自动包含子目录并兼容 Windows 盘符大小写、`\\?\` 前缀与中文路径）。
- **用户提到其他项目名称**：先调用 `list_projects` 查出对应路径，或直接传项目名给 `project`（裸名称自动模糊匹配）。
- **用户明确要求跨全部项目**：传 `all_projects=true`。
- **用户指定了某家 Agent**（如“看一下 Codex 的记录”“查 Claude Code”）：传 `agents=["codex"]` 或 `agents=["claude"]` 或 `agents=["antigravity"]`；未指定时默认查全部三家。

---

## 2. 优先调用只读 MCP 工具（不可用时退回 CLI）

本工具已注册为只读本地 MCP Server `agent-session-search`，**优先直接调用 MCP 工具**（避免命令行中文参数转义与沙箱读路径限制）：

| 需求 | 优先 MCP 工具 | 关键参数 |
|---|---|---|
| 看有哪些项目与各家记录数 | `list_projects` | `agents` |
| 列出某项目的历史会话 | `list_sessions` | `project`、`agents`、`limit`、`offset`、`include_subagents`、`include_unassigned` |
| 按关键词或正则搜历史内容 | `search_sessions` | `query`、`project`、`agents`、`role`、`regex`、`include_tools` |
| 分页读某条会话全文 | `read_session` | `ref`、`offset`、`limit`、`from_end`、`max_chars`、`char_offset`、`include_tools`、`include_thinking` |

### CLI 兜底命令（仅当 MCP 尚未加载或终端直接排查时使用）

Windows PowerShell：

```powershell
$py = "python"
$cli = "$env:USERPROFILE\.agents\skills\agent-session-search\scripts\cli.py"

# 1. 列出所有项目
& $py -X utf8 $cli projects

# 2. 按项目目录列出会话（可加 -a codex / claude / antigravity）
& $py -X utf8 $cli list --project "<项目目录>" -a codex --limit 20

# 3. 按关键词搜索（空格分隔为 AND；可加 --regex）
& $py -X utf8 $cli search "<关键词>" --project "<项目目录>" --limit 10

# 4. 分页读全文（看最新用 --from-end，翻下一页用 --offset <next_offset>）
& $py -X utf8 $cli read "<ref>" --offset 0 --limit 20 --max-chars 16000
```

macOS / Linux 可将 `$cli` 替换为 `~/.agents/skills/agent-session-search/scripts/cli.py` 并用 `python3` 运行。

---

## 3. 标准检索与分页流程

1. **先列表或搜索定位 `ref`**：
   - 用户问“看一下 Codex 的记录” → 调用 `list_sessions(project="<当前cwd>", agents=["codex"], limit=10)`，向用户展示编号、时间、标题与 `ref`；若用户想直接看最新一条进展，可顺手调用 `read_session(ref=..., from_end=true, limit=6)` 摘要汇报。
   - 用户问“搜一下之前关于 XX 的讨论” → 调用 `search_sessions(query="XX", project="<当前cwd>")`，展示命中会话与带 `[#message_index]` 的片段。
2. **精准跳页与连续翻页读全文**：
   - 从搜索片段跳读：把命中片段的 `message_index` 传给 `read_session(ref=..., offset=message_index)`。
   - 继续看下一页：按返回中的 `has_more` 与 `next_offset`，传 `offset=next_offset`。
   - 看最近几轮：传 `from_end=true`；往前翻看更早内容时，传返回中的 `prev_offset`（注意 `from_end=false`）。
   - 单条超长消息被 `max_message_chars` 切分时：按 `truncated_messages[].next_char_offset` 传 `offset=<该条index>, char_offset=<next_char_offset>` 无损续读。
3. **按需展开细节**：默认只展示主对话的 `user` 和 `assistant` 正文；用户明确要看工具命令、文件改动、思考过程或子 Agent 时，再打开 `include_tools=true`、`include_thinking=true` 或 `include_subagents=true`。

---

## 4. 红线边界

- **严格只读**：绝不修改 `~/.claude`、`~/.codex`、`~/.gemini` 下的任何会话文件或 SQLite 数据库。
- **完全离线**：绝不发起网络请求或上传任何记录。
- **如实汇报**：只依据检索到的原文内容作答；若某项目在某家 Agent 下无记录，直接说明无记录（必要时提示是否存在未绑定工作区的会话或可尝试 `all_projects=true`）。
