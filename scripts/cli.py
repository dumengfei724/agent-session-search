#!/usr/bin/env python3
"""本地只读统一 Agent 会话检索命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# 确保以脚本直接运行时可导入同级 session_search 包
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from session_search import SessionSearchEngine  # noqa: E402

_AGENT_LABELS = {
    "claude": "Claude Code",
    "codex": "Codex",
    "antigravity": "Antigravity",
}

_ROLE_LABELS = {
    "user": "用户",
    "assistant": "助手",
    "tool": "工具",
    "thinking": "思考",
    "system": "系统",
}


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _render_projects(res: dict[str, Any]) -> None:
    avail = ", ".join(
        f"{_AGENT_LABELS.get(k, k)}({'可用' if v else '无数据'})"
        for k, v in res["available_agents"].items()
    )
    print(f"数据源状态：{avail}")
    print(f"共发现 {res['total_projects']} 个项目目录：")
    for idx, p in enumerate(res["projects"], 1):
        counts = " / ".join(
            f"{a}:{cnt}" for a, cnt in p["by_agent"].items() if cnt > 0
        )
        print(
            f"  {idx:>2}. {p['project_path']}  "
            f"[共 {p['total_sessions']} 条: {counts}]  最近 {p['latest_updated_at']}"
        )
    un = res.get("unassigned_sessions") or {}
    if un.get("total", 0) > 0:
        print(f"未绑定项目目录会话：{un['total']} 条（使用 --all 或 --include-unassigned 查看）")


def _render_list(res: dict[str, Any]) -> None:
    scope = res["project"] or "全部项目"
    counts = " / ".join(f"{a}:{c}" for a, c in res["by_agent"].items())
    print(
        f"项目范围：{scope}（匹配模式：{res['match_mode']}）｜"
        f"共 {res['total']} 条（{counts}）｜当前显示 {res['offset']}..{res['offset'] + res['returned']}"
    )
    if not res["sessions"]:
        print("（没有找到匹配的会话记录）")
        return
    for idx, s in enumerate(res["sessions"], res["offset"] + 1):
        tags: list[str] = []
        if s.get("is_subagent"):
            tags.append("子Agent")
        if s.get("is_archived"):
            tags.append("已归档")
        tag_str = f" [{'/'.join(tags)}]" if tags else ""
        cnt = f"{s['message_count']}条" if s.get("message_count") is not None else "未知条数"
        print(f"\n{idx}. [{_AGENT_LABELS.get(s['agent'], s['agent'])}]{tag_str} {s['title']}")
        print(f"   ref: {s['ref']}  ｜  时间: {s['updated_at']}  ｜  消息: {cnt}")
        if s.get("project_path"):
            print(f"   项目: {s['project_path']}")
    if res.get("has_more"):
        print(f"\n—— 还有更多记录，下一页请传 --offset {res['next_offset']} ——")
    if res.get("unassigned_skipped"):
        print(f"（另有 {res['unassigned_skipped']} 条未绑定项目目录的会话未计入，可加 --include-unassigned 查看）")


def _render_search(res: dict[str, Any]) -> None:
    scope = res["project"] or "全部项目"
    print(
        f"搜索关键词：{res['query']}  ｜  范围：{scope}  ｜  "
        f"命中 {res['total_hits']} 条会话（当前显示 {res['offset']}..{res['offset'] + res['returned']}）"
    )
    if not res["hits"]:
        print("（未搜索到匹配的会话内容）")
        return
    for idx, h in enumerate(res["hits"], res["offset"] + 1):
        s = h["session"]
        print(
            f"\n{idx}. [{_AGENT_LABELS.get(s['agent'], s['agent'])}] {s['title']}  "
            f"(命中 {h['match_count']} 次)"
        )
        print(f"   ref: {s['ref']}  ｜  时间: {s['updated_at']}  ｜  项目: {s.get('project_path') or '未绑定'}")
        for sn in h["snippets"]:
            rlabel = _ROLE_LABELS.get(sn["role"], sn["role"])
            print(f"   - [#{sn['message_index']} {rlabel} {sn['timestamp']}] {sn['snippet']}")
    if res.get("has_more"):
        print(f"\n—— 还有更多命中结果，下一页请传 --offset {res['next_offset']} ——")


def _render_read(res: dict[str, Any]) -> None:
    s = res["session"]
    rng = res["returned_range"]
    print(f"会话：[{_AGENT_LABELS.get(s['agent'], s['agent'])}] {s['title']}")
    print(
        f"ref: {s['ref']}  ｜  项目: {s.get('project_path') or '未绑定'}  ｜  "
        f"最近更新: {s['updated_at']}"
    )
    print(
        f"分页：第 {rng[0]}..{rng[1]} 条 / 共 {res['total_messages']} 条消息"
        f"（本页 {res['chars_returned']} 字符）"
    )
    print("=" * 72)
    for m in res["messages"]:
        rlabel = _ROLE_LABELS.get(m["role"], m["role"])
        ts = f" {m['timestamp']}" if m.get("timestamp") else ""
        print(f"\n[#{m['index']} {rlabel}{ts}]")
        print(m["text"])
        if "text_slice" in m:
            tslice = m["text_slice"]
            if tslice.get("has_more_chars"):
                print(
                    f"  [该消息过长已截断：显示字符 {tslice['shown_range'][0]}..{tslice['shown_range'][1]}"
                    f" / 共 {tslice['total_chars']}；续读请传 --offset {m['index']} "
                    f"--char-offset {tslice['next_char_offset']}]"
                )
    print("\n" + "=" * 72)
    nav: list[str] = []
    if res.get("has_prev"):
        nav.append(f"上一页 --offset {res['prev_offset']}")
    if res.get("has_more"):
        nav.append(f"下一页 --offset {res['next_offset']}")
    if nav:
        print("翻页提示：" + "  ｜  ".join(nav))
    else:
        print("（已到会话末尾）")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="agent-session-search",
        description="本地只读统一 Agent 会话检索工具（Claude Code / Codex / Antigravity）",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    # projects
    p_proj = sub.add_parser("projects", help="汇总三家 Agent 已有的项目目录与会话数量")
    p_proj.add_argument("-a", "--agent", action="append", help="筛选 agent（可重复指定）")
    p_proj.add_argument("--include-subagents", action="store_true", help="包含子 Agent 会话")
    p_proj.add_argument("--no-archived", action="store_true", help="排除已归档会话")
    p_proj.add_argument("--json", action="store_true", help="输出 JSON")

    # list
    p_list = sub.add_parser("list", help="按项目目录或全局列出会话")
    p_list.add_argument("-p", "--project", default=None, help="项目目录路径或项目名（不传则查全部）")
    p_list.add_argument("--all", dest="all_projects", action="store_true", help="跨全部项目列出")
    p_list.add_argument("-a", "--agent", action="append", help="筛选 agent（claude/codex/antigravity）")
    p_list.add_argument("--match", default="subtree", choices=["subtree", "exact", "fuzzy"], help="路径匹配模式")
    p_list.add_argument("--include-subagents", action="store_true", help="包含子 Agent 会话")
    p_list.add_argument("--no-archived", action="store_true", help="排除已归档会话")
    p_list.add_argument("--include-unassigned", action="store_true", help="包含未绑定工作区的会话")
    p_list.add_argument("-n", "--limit", type=int, default=20, help="每页条数")
    p_list.add_argument("--offset", type=int, default=0, help="起始偏移量")
    p_list.add_argument("--json", action="store_true", help="输出 JSON")

    # search
    p_search = sub.add_parser("search", help="按关键词或正则搜索历史会话")
    p_search.add_argument("query", help="搜索关键词（空格分隔表示 AND）或正则表达式")
    p_search.add_argument("-p", "--project", default=None, help="项目目录路径或项目名")
    p_search.add_argument("--all", dest="all_projects", action="store_true", help="跨全部项目搜索")
    p_search.add_argument("-a", "--agent", action="append", help="筛选 agent")
    p_search.add_argument("--match", default="subtree", choices=["subtree", "exact", "fuzzy"], help="路径匹配模式")
    p_search.add_argument("--role", default="all", choices=["all", "user", "assistant"], help="限定发言角色")
    p_search.add_argument("--regex", action="store_true", help="按正则表达式匹配")
    p_search.add_argument("--include-subagents", action="store_true", help="包含子 Agent 会话")
    p_search.add_argument("--no-archived", action="store_true", help="排除已归档会话")
    p_search.add_argument("--include-tools", action="store_true", help="同时搜索工具调用记录")
    p_search.add_argument("--include-unassigned", action="store_true", help="包含未绑定工作区的会话")
    p_search.add_argument("-n", "--limit", type=int, default=20, help="返回会话数上限")
    p_search.add_argument("--offset", type=int, default=0, help="分页偏移量")
    p_search.add_argument("--max-snippets", type=int, default=3, help="每条会话最多展示片段数")
    p_search.add_argument("--json", action="store_true", help="输出 JSON")

    # read
    p_read = sub.add_parser("read", help="分页读取单条会话全文")
    p_read.add_argument("ref", help="会话标识（如 codex:01234567 或唯一前缀）")
    p_read.add_argument("-a", "--agent", default=None, help="当 ref 未带前缀时显式指定 agent")
    p_read.add_argument("--offset", type=int, default=0, help="起始消息序号（0-based）")
    p_read.add_argument("-n", "--limit", type=int, default=20, help="本页最多消息条数")
    p_read.add_argument("--from-end", action="store_true", help="从会话末尾倒数读取")
    p_read.add_argument("--max-chars", type=int, default=16000, help="单页字符预算（0 为不限）")
    p_read.add_argument("--max-message-chars", type=int, default=12000, help="单条消息截断阈值（0 为不限）")
    p_read.add_argument("--char-offset", type=int, default=0, help="首条超长消息续读字符偏移")
    p_read.add_argument("--include-tools", action="store_true", help="包含工具调用与输出")
    p_read.add_argument("--include-thinking", action="store_true", help="包含思考过程")
    p_read.add_argument("--include-system", action="store_true", help="包含系统消息")
    p_read.add_argument("--roles", default=None, help="角色白名单（逗号分隔，如 user,assistant）")
    p_read.add_argument("--json", action="store_true", help="输出 JSON")

    return ap


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    engine = SessionSearchEngine()

    try:
        if args.command == "projects":
            res = engine.list_projects(
                agents=args.agent,
                include_subagents=args.include_subagents,
                include_archived=not args.no_archived,
            )
            if args.json:
                _print_json(res)
            else:
                _render_projects(res)

        elif args.command == "list":
            res = engine.list_sessions(
                project=args.project,
                all_projects=args.all_projects,
                agents=args.agent,
                match_mode=args.match,
                include_subagents=args.include_subagents,
                include_archived=not args.no_archived,
                include_unassigned=args.include_unassigned,
                limit=args.limit,
                offset=args.offset,
            )
            if args.json:
                _print_json(res)
            else:
                _render_list(res)

        elif args.command == "search":
            res = engine.search_sessions(
                query=args.query,
                project=args.project,
                all_projects=args.all_projects,
                agents=args.agent,
                match_mode=args.match,
                role=args.role,
                regex=args.regex,
                include_subagents=args.include_subagents,
                include_archived=not args.no_archived,
                include_tools=args.include_tools,
                include_unassigned=args.include_unassigned,
                limit=args.limit,
                offset=args.offset,
                max_snippets_per_session=args.max_snippets,
            )
            if args.json:
                _print_json(res)
            else:
                _render_search(res)

        elif args.command == "read":
            res = engine.read_session(
                ref=args.ref,
                agent=args.agent,
                offset=args.offset,
                limit=args.limit,
                from_end=args.from_end,
                max_chars=args.max_chars,
                max_message_chars=args.max_message_chars,
                char_offset=args.char_offset,
                include_tools=args.include_tools,
                include_thinking=args.include_thinking,
                include_system=args.include_system,
                roles=args.roles,
            )
            if args.json:
                _print_json(res)
            else:
                _render_read(res)

        return 0
    except ValueError as e:
        if getattr(args, "json", False):
            _print_json({"error": str(e)})
        else:
            print(f"参数错误：{e}", file=sys.stderr)
        return 2
    except Exception as e:
        if getattr(args, "json", False):
            _print_json({"error": f"{type(e).__name__}: {e}"})
        else:
            print(f"执行失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
