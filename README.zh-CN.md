# agent-session-search

<p align="left">
  <a href="README.md">English</a> | <strong>简体中文</strong>
</p>

本地只读、零联网、零第三方依赖的统一 AI Agent 会话检索工具（**CLI + 共享 Skill + 只读 MCP Server**）。

在 **Claude Code、Codex、Antigravity** 任一客户端中，用一句自然语言（例如“看一下 Codex 的记录”“查一下 Claude Code 之前怎么做的”“搜一下之前关于 XX 的讨论”“把第 1 条翻下一页”）即可按项目目录统一查出三家 Agent 的历史会话，支持**列出、全文检索与无损分页读全文**。

---

## 核心特性

- **三家全量覆盖**：
  - **Claude Code**：读取 `~/.claude/projects/**/*.jsonl` 与 `~/.claude/history.jsonl`，从记录内真实 `cwd` 匹配项目（不依赖被替换为 `-` 的目录名，完整支持中文 Windows 路径）。
  - **Codex**：合并 `~/.codex/state_5.sqlite`、`thread_history_1.sqlite`、`session_index.jsonl` 与 `sessions/`、`archived_sessions/` 中的 `rollout-*.jsonl`——不仅能读实时日志，也能检索磁盘 rollout 已被清理的全部 SQLite 历史线程，并自动过滤系统注入上下文壳与重复消息。
  - **Antigravity**：合并 `~/.gemini/antigravity/conversation_summaries.db`、`~/.gemini/config/projects/*.json`、`annotations/*.pbtxt` 与 `brain/<id>/.system_generated/logs/transcript_full.jsonl`（自动解包 `<USER_REQUEST>`，旧会话自动回退 FTS）。
- **严格只读与完全离线**：
  - 纯 Python 3.11+ 标准库实现，零第三方包，代码层不引入任何网络请求模块（测试中强制断言不加载 `socket` / `http.client` / `urllib.request`）。
  - **SQLite WAL 零写入策略**：无非空 `-wal` 时使用 `mode=ro&immutable=1` 直读，不建 `-shm`、不改 `mtime`；当小型元数据库存在活跃未落盘 `-wal` 时，仅通过纯只读二进制流复制到系统隔离临时目录读取最新记录，读完即毁，**绝不向三家 Agent 原目录写入任何文件或锁**。
- **中文与 Windows 路径友好**：
  - 统一规范化 Windows 长路径前缀 `\\?\`、盘符大小写、`file:///e%3A/%E7%A4%BA...` URI 编码，支持 `subtree`（含子目录且防前缀误匹配）、`exact`、`fuzzy` 与裸项目名匹配。
  - 中文与英文混合检索原生支持子串、多词 AND 与正则匹配，返回命中片段及对应 `message_index`，可直接跳页读全文。
- **无损分页读全文**：
  - 同时支持消息条数（`offset` / `limit`）、单页字符预算（`max_chars`）、末尾倒读（`from_end`）以及单条超长消息字符级续读（`char_offset`），不爆上下文且不丢内容。
- **MCP + 共享 Skill 双层触发**：
  - 全部 MCP 工具声明只读标注（`readOnlyHint: true`, `destructiveHint: false`, `openWorldHint: false`）并在 `initialize.instructions` 中提供路由指引，配合三家共享的 `SKILL.md`，自然语言触发稳定。

---

## 环境要求

- Python 3.11 或更高版本（仅使用标准库，无需 `pip install`）
- Windows / macOS / Linux 均可运行

---

## 快速安装

克隆仓库后运行一键安装脚本（会自动备份待修改的客户端配置文件，并校验 JSON/TOML 语法）：

```bash
git clone https://github.com/dumengfei724/agent-session-search.git
cd agent-session-search
python install.py
```

常用参数：

```bash
# 先预演将执行的操作，不实际写盘
python install.py --dry-run

# 仅安装共享 Skill（不修改任何客户端 MCP 配置文件）
python install.py --skill-only

# 只安装到指定客户端
python install.py --agents claude,codex

# 卸载 MCP 注册与 Skill 软链
python install.py --uninstall
```

安装完成后，**重启或重载 Claude Code、Codex、Antigravity** 使只读 MCP Server 生效。

---

## 自然语言使用示例

在任意项目目录下直接向 Claude Code、Codex 或 Antigravity 提问：

- “看一下 Codex 在这个项目的记录”
- “查一下 Claude Code 之前是怎么处理缓存一致性的”
- “搜一下三家 Agent 里关于接口限流的讨论”
- “把第 1 条记录从头读一下，再翻下一页”
- “看一下最近几轮对话进展，并展开工具调用记录”

---

## MCP 工具一览

MCP 服务名：`agent-session-search`（Stdio 传输，全部标注为只读）：

| 工具名 | 功能 | 常用参数 |
|---|---|---|
| `list_projects` | 汇总三家已记录的项目目录与各家会话数 | `agents`, `include_subagents`, `include_archived` |
| `list_sessions` | 按项目目录或全局列出会话（时间倒序） | `project`, `all_projects`, `agents`, `match_mode`, `limit`, `offset`, `include_subagents`, `include_unassigned` |
| `search_sessions` | 按关键词（空格 AND）或正则跨三家检索 | `query`, `project`, `all_projects`, `agents`, `role`, `regex`, `include_tools`, `limit`, `offset` |
| `read_session` | 按 `ref`（如 `codex:<id>`）分页读取完整对话 | `ref`, `offset`, `limit`, `from_end`, `max_chars`, `max_message_chars`, `char_offset`, `include_tools`, `include_thinking`, `roles` |

---

## CLI 命令行用法

也可直接在终端运行 `scripts/cli.py`（加 `--json` 输出结构化 JSON）：

```bash
# 列出三家项目汇总
python -X utf8 scripts/cli.py projects

# 按项目目录列出全部三家会话
python -X utf8 scripts/cli.py list --project "/path/to/project" --limit 20

# 仅看 Codex 会话
python -X utf8 scripts/cli.py list --project "/path/to/project" -a codex

# 搜索关键词（空格分隔表示 AND）
python -X utf8 scripts/cli.py search "缓存 一致性" --project "/path/to/project"

# 分页读全文（看末尾最新几轮可加 --from-end）
python -X utf8 scripts/cli.py read "codex:01234567" --offset 0 --limit 20 --max-chars 16000
```

---

## 目录结构

```text
agent-session-search/
├─ SKILL.md                          # 三家共享自然语言触发规范
├─ install.py                        # 跨平台安装 / 卸载脚本（自动备份配置）
├─ README.md                         # 英文文档
├─ README.zh-CN.md                   # 中文文档
├─ LICENSE                           # MIT
└─ scripts/
   ├─ cli.py                         # UTF-8 命令行入口
   ├─ mcp_server.py                  # 纯标准库 JSON-RPC 2.0 只读 MCP Server
   ├─ session_search/
   │  ├─ models.py                   # 统一数据模型
   │  ├─ paths.py                    # Windows / POSIX / URI 路径规范化与匹配
   │  ├─ readonly_io.py              # 只读流与 SQLite WAL 零写入安全读取
   │  ├─ engine.py                   # 统一列表、检索与分页引擎
   │  └─ providers/
   │     ├─ claude.py                # Claude Code 解析器
   │     ├─ codex.py                 # Codex（SQLite + rollout）解析器
   │     └─ antigravity.py           # Antigravity（DB + transcript）解析器
   └─ tests/
      ├─ test_session_search.py      # 核心引擎、零写入与 MCP 协议测试
      └─ test_install.py             # 安装/卸载脚本隔离测试
```

---

## 运行测试

```bash
python -X utf8 -m unittest discover -s scripts/tests -v
```

测试全部在隔离临时目录运行，覆盖三家解析器固件、活跃 SQLite WAL 零写入不变量、零网络模块导入检查、MCP Stdio 真实子进程通信以及安装/卸载脚本幂等性。

---

## License

[MIT](./LICENSE)
