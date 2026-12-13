#!/usr/bin/env python3
"""纯标准库只读 MCP Stdio Server（零外部依赖、零联网、零写入）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from session_search import SessionSearchEngine, __version__  # noqa: E402

_SUPPORTED_PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18"}
_DEFAULT_PROTOCOL = "2025-03-26"

_SERVER_INSTRUCTIONS = (
    "本地只读统一 Agent 会话检索服务，支持查询本机 Claude Code、Codex、Antigravity 三家历史会话。"
    "当用户提到查看某家 Agent 的历史记录、搜索之前的讨论、或分页阅读过往会话全文时，优先调用本服务的工具："
    "1) 先用 list_sessions（默认传入当前项目目录 project）或 search_sessions 定位会话 ref；"
    "2) 若用户提及项目简称不确定完整路径，先调用 list_projects；"
    "3) 再用 read_session 按 ref 分页读取全文（最新进展可设 from_end=true，翻页传入 next_offset）。"
    "全部工具严格本地只读，不联网、不修改任何 Agent 数据。"
)

_READONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

_TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_projects",
        "description": (
            "汇总本机 Claude Code、Codex、Antigravity 三家已记录的所有项目目录、各家会话数量与最近活动时间。"
            "用于不确定项目完整路径或需要总览跨项目分布时调用。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agents": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["claude", "codex", "antigravity"]},
                    "description": "限定查询的 agent 列表，不传则查询全部三家。",
                },
                "include_subagents": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否统计子 Agent 会话。",
                },
                "include_archived": {
                    "type": "boolean",
                    "default": True,
                    "description": "是否包含已归档会话。",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _READONLY_ANNOTATIONS,
    },
    {
        "name": "list_sessions",
        "description": (
            "按项目目录或跨全部项目列出 Claude Code、Codex、Antigravity 的历史会话（按最近更新时间倒序），支持分页。"
            "返回会话 ref、标题、时间、项目路径与消息数。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": "项目目录绝对路径或项目名（建议默认传当前工作区路径）。不传且 all_projects=true 时查全局。",
                },
                "all_projects": {
                    "type": "boolean",
                    "default": False,
                    "description": "为 true 时忽略 project 过滤，列出全部项目的会话。",
                },
                "agents": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["claude", "codex", "antigravity"]},
                    "description": "限定查询的 agent 列表（claude / codex / antigravity），不传则查全部三家。",
                },
                "match_mode": {
                    "type": "string",
                    "enum": ["subtree", "exact", "fuzzy"],
                    "default": "subtree",
                    "description": "路径匹配方式：subtree（默认，含子目录）、exact（精确）、fuzzy（模糊包含）。",
                },
                "include_subagents": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否包含子 Agent 会话（默认只显示主对话）。",
                },
                "include_archived": {
                    "type": "boolean",
                    "default": True,
                    "description": "是否包含已归档会话（默认包含）。",
                },
                "include_unassigned": {
                    "type": "boolean",
                    "default": False,
                    "description": "按项目过滤时是否同时包含未绑定工作区的会话（如 Antigravity 的 outside-of-project）。",
                },
                "limit": {
                    "type": "integer",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 200,
                    "description": "每页返回会话数量。",
                },
                "offset": {
                    "type": "integer",
                    "default": 0,
                    "minimum": 0,
                    "description": "分页起始偏移量。",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _READONLY_ANNOTATIONS,
    },
    {
        "name": "search_sessions",
        "description": (
            "在 Claude Code、Codex、Antigravity 的历史会话中按关键词（支持中英文、空格分隔 AND）或正则检索，"
            "返回命中会话、命中片段与对应 message_index（可直接传给 read_session 的 offset 跳转阅读）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "检索关键词（空格分隔表示全部包含）或正则表达式。",
                },
                "project": {
                    "type": "string",
                    "description": "限定项目目录路径或项目名（建议默认传当前工作区路径）。",
                },
                "all_projects": {
                    "type": "boolean",
                    "default": False,
                    "description": "为 true 时跨全部项目搜索。",
                },
                "agents": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["claude", "codex", "antigravity"]},
                    "description": "限定 agent 列表，不传则搜索全部三家。",
                },
                "match_mode": {
                    "type": "string",
                    "enum": ["subtree", "exact", "fuzzy"],
                    "default": "subtree",
                    "description": "路径匹配方式。",
                },
                "role": {
                    "type": "string",
                    "enum": ["all", "user", "assistant"],
                    "default": "all",
                    "description": "限定检索发言角色。",
                },
                "regex": {
                    "type": "boolean",
                    "default": False,
                    "description": "为 true 时将 query 视为正则表达式。",
                },
                "include_subagents": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否包含子 Agent 会话。",
                },
                "include_archived": {
                    "type": "boolean",
                    "default": True,
                    "description": "是否包含已归档会话。",
                },
                "include_tools": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否同时搜索工具调用与输出内容。",
                },
                "include_unassigned": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否包含未绑定工作区的会话。",
                },
                "limit": {
                    "type": "integer",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 100,
                    "description": "最多返回命中会话数。",
                },
                "offset": {
                    "type": "integer",
                    "default": 0,
                    "minimum": 0,
                    "description": "分页起始偏移量。",
                },
                "max_snippets_per_session": {
                    "type": "integer",
                    "default": 3,
                    "minimum": 1,
                    "maximum": 10,
                    "description": "每条会话最多返回的命中片段数。",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "annotations": _READONLY_ANNOTATIONS,
    },
    {
        "name": "read_session",
        "description": (
            "按会话标识 ref（如 'codex:01234567...' 或唯一前缀）分页读取完整对话内容。"
            "支持按消息序号翻页（offset/limit/next_offset）、从末尾倒读（from_end=true）、"
            "单页字符预算（max_chars）与超长单条消息无损续读（char_offset）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {
                    "type": "string",
                    "description": "会话复合标识（格式 '<agent>:<session_id>'，支持唯一前缀），由 list_sessions/search_sessions 返回。",
                },
                "agent": {
                    "type": "string",
                    "enum": ["claude", "codex", "antigravity"],
                    "description": "可选；未在 ref 中带前缀时指定 agent。",
                },
                "session_id": {
                    "type": "string",
                    "description": "可选；与 agent 搭配替代 ref。",
                },
                "offset": {
                    "type": "integer",
                    "default": 0,
                    "minimum": 0,
                    "description": "消息起始偏移量（0-based）。当 from_end=true 时表示距末尾的偏移条数。",
                },
                "limit": {
                    "type": "integer",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 200,
                    "description": "单页最多返回消息条数。",
                },
                "from_end": {
                    "type": "boolean",
                    "default": False,
                    "description": "为 true 时从会话末尾读取最近的消息。",
                },
                "max_chars": {
                    "type": "integer",
                    "default": 16000,
                    "minimum": 0,
                    "description": "单页总字符预算（0 表示不限制，至少返回 1 条消息）。",
                },
                "max_message_chars": {
                    "type": "integer",
                    "default": 12000,
                    "minimum": 0,
                    "description": "单条消息截断上限（0 表示不截断；超长时可配合 char_offset 续读）。",
                },
                "char_offset": {
                    "type": "integer",
                    "default": 0,
                    "minimum": 0,
                    "description": "本页首条消息的字符续读偏移量。",
                },
                "include_tools": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否包含工具调用与执行结果。",
                },
                "include_thinking": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否包含模型思考过程。",
                },
                "include_system": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否包含系统提示/错误事件。",
                },
                "roles": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["user", "assistant", "tool", "thinking", "system"]},
                    "description": "可选角色过滤列表。",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _READONLY_ANNOTATIONS,
    },
]


class StdioMCPServer:
    """最小化 MCP Stdio JSON-RPC 2.0 服务端。"""

    def __init__(self, engine: SessionSearchEngine | None = None) -> None:
        self.engine = engine or SessionSearchEngine()

    def _dispatch_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "list_projects":
            return self.engine.list_projects(
                agents=args.get("agents"),
                include_subagents=bool(args.get("include_subagents", False)),
                include_archived=bool(args.get("include_archived", True)),
            )
        if name == "list_sessions":
            return self.engine.list_sessions(
                project=args.get("project"),
                all_projects=bool(args.get("all_projects", False)),
                agents=args.get("agents"),
                match_mode=str(args.get("match_mode", "subtree")),
                include_subagents=bool(args.get("include_subagents", False)),
                include_archived=bool(args.get("include_archived", True)),
                include_unassigned=bool(args.get("include_unassigned", False)),
                limit=int(args.get("limit", 20)),
                offset=int(args.get("offset", 0)),
            )
        if name == "search_sessions":
            return self.engine.search_sessions(
                query=str(args.get("query", "")),
                project=args.get("project"),
                all_projects=bool(args.get("all_projects", False)),
                agents=args.get("agents"),
                match_mode=str(args.get("match_mode", "subtree")),
                role=str(args.get("role", "all")),
                regex=bool(args.get("regex", False)),
                include_subagents=bool(args.get("include_subagents", False)),
                include_archived=bool(args.get("include_archived", True)),
                include_tools=bool(args.get("include_tools", False)),
                include_unassigned=bool(args.get("include_unassigned", False)),
                limit=int(args.get("limit", 20)),
                offset=int(args.get("offset", 0)),
                max_snippets_per_session=int(args.get("max_snippets_per_session", 3)),
            )
        if name == "read_session":
            return self.engine.read_session(
                ref=args.get("ref"),
                agent=args.get("agent"),
                session_id=args.get("session_id"),
                offset=int(args.get("offset", 0)),
                limit=int(args.get("limit", 20)),
                from_end=bool(args.get("from_end", False)),
                max_chars=int(args.get("max_chars", 16000)),
                max_message_chars=int(args.get("max_message_chars", 12000)),
                char_offset=int(args.get("char_offset", 0)),
                include_tools=bool(args.get("include_tools", False)),
                include_thinking=bool(args.get("include_thinking", False)),
                include_system=bool(args.get("include_system", False)),
                roles=args.get("roles"),
            )
        raise ValueError(f"未知工具：{name}")

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        # 通知类消息（无 id）无需响应
        if req_id is None:
            return None

        if method == "initialize":
            client_proto = str(params.get("protocolVersion") or "")
            proto = client_proto if client_proto in _SUPPORTED_PROTOCOLS else _DEFAULT_PROTOCOL
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": "agent-session-search",
                        "version": __version__,
                    },
                    "instructions": _SERVER_INSTRUCTIONS,
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _TOOLS}}

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") or {}
            if not isinstance(tool_args, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": "参数错误：arguments 必须为 JSON 对象"}],
                        "isError": True,
                    },
                }
            try:
                data = self._dispatch_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(data, ensure_ascii=False, indent=2),
                            }
                        ],
                        "isError": False,
                    },
                }
            except Exception as e:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"工具执行失败：{e}"}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_forever(self) -> None:
        stdin = sys.stdin.buffer
        stdout = sys.stdout.buffer
        for raw_line in stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line.decode("utf-8", errors="replace"))
            except Exception as e:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {e}"},
                }
                stdout.write((json.dumps(err_resp, ensure_ascii=False) + "\n").encode("utf-8"))
                stdout.flush()
                continue

            if not isinstance(req, dict):
                continue
            resp = self.handle_message(req)
            if resp is not None:
                stdout.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                stdout.flush()


def main() -> int:
    StdioMCPServer().serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
