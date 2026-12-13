"""Codex 本地会话只读解析器（state_5.sqlite + thread_history_1.sqlite + rollout-*.jsonl）。"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from ..models import MessageEntry, SessionMeta
from ..paths import clean_display_path, normalize_path_key
from ..readonly_io import (
    format_local_time,
    iter_jsonl,
    make_preview,
    open_sqlite_readonly,
    parse_timestamp,
    read_first_line,
    sqlite_table_columns,
)

# Codex rollout 中以 user 角色注入的系统上下文壳前缀（非用户原话）
_INJECTED_USER_PREFIXES = (
    "# AGENTS.md instructions for ",
    "<INSTRUCTIONS>",
    "<environment_context>",
    "<permissions instructions>",
    "<collaboration_mode>",
    "<turn_aborted>",
    "<user_instructions>",
    "<skill>",
)

_ROLLOUT_ID_RE = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$",
    re.IGNORECASE,
)


def _is_injected_user_prompt(text: str) -> bool:
    s = text.lstrip()
    return any(s.startswith(prefix) for prefix in _INJECTED_USER_PREFIXES)


def _compact_json(obj: Any, limit: int = 300) -> str:
    try:
        s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        s = str(obj)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _extract_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                txt = item.get("text")
                if txt:
                    parts.append(str(txt))
        return "\n".join(parts).strip()
    return ""


def _resolve_disk_rollout(raw_path: str | None) -> Path | None:
    if not raw_path:
        return None
    cleaned = clean_display_path(raw_path)
    if not cleaned:
        return None
    p = Path(cleaned)
    try:
        if p.is_file():
            return p
    except OSError:
        pass
    return None


def _is_subagent_row(
    thread_id: str,
    thread_source: str | None,
    source: str | None,
    child_ids: set[str],
) -> bool:
    if thread_id in child_ids:
        return True
    ts = (thread_source or "").lower()
    if ts in ("subagent", "guardian_review"):
        return True
    src = (source or "").lower()
    if '"subagent"' in src or src == "subagent":
        return True
    return False


class CodexProvider:
    """合并读取 Codex SQLite（state_5 + thread_history_1）与磁盘 rollout-*.jsonl。"""

    name = "codex"

    def __init__(self, base_dir: Path | None = None) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else (Path.home() / ".codex")

    @property
    def state_db(self) -> Path:
        return self.base_dir / "state_5.sqlite"

    @property
    def history_db(self) -> Path:
        return self.base_dir / "thread_history_1.sqlite"

    @property
    def index_file(self) -> Path:
        return self.base_dir / "session_index.jsonl"

    @property
    def sessions_dir(self) -> Path:
        return self.base_dir / "sessions"

    @property
    def archived_dir(self) -> Path:
        return self.base_dir / "archived_sessions"

    def is_available(self) -> bool:
        return self.state_db.is_file() or self.sessions_dir.is_dir() or self.archived_dir.is_dir()

    def _load_thread_index(self) -> dict[str, str]:
        """读取 session_index.jsonl -> {thread_id: thread_name}。"""
        names: dict[str, str] = {}
        if not self.index_file.is_file():
            return names
        for obj in iter_jsonl(self.index_file):
            tid = obj.get("id")
            tname = obj.get("thread_name")
            if tid and tname:
                names[str(tid)] = str(tname).strip()
        return names

    def _walk_rollouts(self) -> dict[str, tuple[Path, bool, float]]:
        """扫描 sessions/ 与 archived_sessions/ 下的 rollout-*.jsonl。"""
        found: dict[str, tuple[Path, bool, float]] = {}
        for directory, is_arch in ((self.sessions_dir, False), (self.archived_dir, True)):
            if not directory.is_dir():
                continue
            for file_path in directory.rglob("rollout-*.jsonl"):
                try:
                    mtime = file_path.stat().st_mtime
                except OSError:
                    continue
                m = _ROLLOUT_ID_RE.search(file_path.name)
                tid = m.group(1) if m else ""
                if not tid:
                    first = read_first_line(file_path)
                    try:
                        meta = json.loads(first).get("payload") or {}
                        tid = str(meta.get("id") or "")
                    except Exception:
                        tid = ""
                if not tid:
                    tid = file_path.stem
                prev = found.get(tid)
                if prev is None or mtime > prev[2]:
                    found[tid] = (file_path, is_arch, mtime)
        return found

    def _load_history_counts(self) -> dict[str, int]:
        """从 thread_history_1.sqlite 批量统计每条线程的可见对话项数（零写入）。"""
        counts: dict[str, int] = {}
        if not self.history_db.is_file():
            return counts
        try:
            with open_sqlite_readonly(self.history_db) as conn:
                cols = sqlite_table_columns(conn, "thread_items")
                if not {"thread_id", "item_type"}.issubset(cols):
                    return counts
                rows = conn.execute(
                    "SELECT thread_id, COUNT(*) AS cnt FROM thread_items "
                    "WHERE item_type IN ('userMessage', 'agentMessage', 'plan') "
                    "GROUP BY thread_id"
                ).fetchall()
                for r in rows:
                    counts[str(r["thread_id"])] = int(r["cnt"])
        except (sqlite3.Error, OSError):
            pass
        return counts

    def list_sessions(
        self,
        include_subagents: bool = False,
        include_archived: bool = True,
    ) -> list[SessionMeta]:
        thread_names = self._load_thread_index()
        disk_rollouts = self._walk_rollouts()
        history_counts = self._load_history_counts()
        sessions_by_id: dict[str, SessionMeta] = {}
        child_ids: set[str] = set()

        # 1. 从 state_5.sqlite 读取主索引（覆盖全部历史线程）
        if self.state_db.is_file():
            try:
                with open_sqlite_readonly(self.state_db) as conn:
                    edge_cols = sqlite_table_columns(conn, "thread_spawn_edges")
                    if "child_thread_id" in edge_cols:
                        for r in conn.execute("SELECT child_thread_id FROM thread_spawn_edges"):
                            if r["child_thread_id"]:
                                child_ids.add(str(r["child_thread_id"]))

                    tcols = sqlite_table_columns(conn, "threads")
                    if "id" in tcols and "cwd" in tcols:
                        select_fields = [
                            c
                            for c in (
                                "id",
                                "rollout_path",
                                "created_at",
                                "updated_at",
                                "created_at_ms",
                                "updated_at_ms",
                                "source",
                                "thread_source",
                                "cwd",
                                "title",
                                "name",
                                "first_user_message",
                                "preview",
                                "archived",
                            )
                            if c in tcols
                        ]
                        sql = f"SELECT {', '.join(select_fields)} FROM threads"
                        for row in conn.execute(sql):
                            row_d = dict(row)
                            tid = str(row_d["id"])
                            is_arch = bool(row_d.get("archived"))
                            is_sub = _is_subagent_row(
                                tid,
                                row_d.get("thread_source"),
                                row_d.get("source"),
                                child_ids,
                            )
                            if not include_subagents and is_sub:
                                continue
                            if not include_archived and is_arch:
                                continue

                            # 判断是否有实时磁盘 rollout 文件
                            disk_info = disk_rollouts.get(tid)
                            disk_path = disk_info[0] if disk_info else _resolve_disk_rollout(row_d.get("rollout_path"))
                            has_sqlite_hist = tid in history_counts
                            if disk_path is None and not has_sqlite_hist:
                                # 无消息内容且无文件的空记录：仅保留有标题/首条消息者
                                if not (row_d.get("first_user_message") or row_d.get("title")):
                                    continue

                            created_ts = parse_timestamp(row_d.get("created_at_ms") or row_d.get("created_at"))
                            updated_ts = parse_timestamp(row_d.get("updated_at_ms") or row_d.get("updated_at"))
                            if disk_info and disk_info[2] > updated_ts:
                                updated_ts = disk_info[2]

                            cwd_raw = row_d.get("cwd") or ""
                            disp_path = clean_display_path(cwd_raw)
                            path_key = normalize_path_key(cwd_raw)

                            raw_title = (
                                thread_names.get(tid)
                                or (row_d.get("name") or "").strip()
                                or (row_d.get("title") or "").strip()
                                or (row_d.get("first_user_message") or "").strip()
                            )
                            title = make_preview(raw_title, 80) or tid[:16]
                            preview = make_preview(
                                row_d.get("preview") or row_d.get("first_user_message") or raw_title,
                                120,
                            )

                            if disk_path and has_sqlite_hist:
                                kind = "sqlite+jsonl"
                            elif disk_path:
                                kind = "jsonl"
                            else:
                                kind = "sqlite"

                            sessions_by_id[tid] = SessionMeta(
                                agent=self.name,
                                session_id=tid,
                                title=title,
                                project_path=disp_path,
                                project_key=path_key,
                                workspace_paths=[disp_path] if disp_path else [],
                                workspace_keys=[path_key] if path_key else [],
                                created_at=format_local_time(created_ts),
                                updated_at=format_local_time(updated_ts),
                                updated_ts=updated_ts,
                                message_count=history_counts.get(tid),
                                is_subagent=is_sub,
                                is_archived=is_arch or (disk_info[1] if disk_info else False),
                                source_kind=kind,
                                preview=preview,
                                source_path=str(disk_path) if disk_path else "",
                            )
            except (sqlite3.Error, OSError):
                pass

        # 2. 补充尚未写入 state_5.sqlite 的实时磁盘 rollout 文件
        for tid, (file_path, is_arch, mtime) in disk_rollouts.items():
            if tid in sessions_by_id:
                continue
            if not include_archived and is_arch:
                continue
            first = read_first_line(file_path)
            meta_payload: dict[str, Any] = {}
            try:
                first_obj = json.loads(first)
                if first_obj.get("type") == "session_meta":
                    meta_payload = first_obj.get("payload") or {}
            except Exception:
                pass

            src = meta_payload.get("source")
            src_str = json.dumps(src, ensure_ascii=False) if isinstance(src, dict) else str(src or "")
            is_sub = _is_subagent_row(
                tid,
                meta_payload.get("thread_source"),
                src_str,
                child_ids,
            ) or bool(meta_payload.get("parent_thread_id"))
            if not include_subagents and is_sub:
                continue

            cwd_raw = meta_payload.get("cwd") or ""
            disp_path = clean_display_path(cwd_raw)
            path_key = normalize_path_key(cwd_raw)
            created_ts = parse_timestamp(meta_payload.get("timestamp")) or mtime
            title = make_preview(thread_names.get(tid) or "", 80) or tid[:16]

            sessions_by_id[tid] = SessionMeta(
                agent=self.name,
                session_id=tid,
                title=title,
                project_path=disp_path,
                project_key=path_key,
                workspace_paths=[disp_path] if disp_path else [],
                workspace_keys=[path_key] if path_key else [],
                created_at=format_local_time(created_ts),
                updated_at=format_local_time(mtime),
                updated_ts=mtime,
                message_count=history_counts.get(tid),
                is_subagent=is_sub,
                is_archived=is_arch,
                source_kind="jsonl",
                preview=title,
                source_path=str(file_path),
            )

        out = list(sessions_by_id.values())
        out.sort(key=lambda s: s.updated_ts, reverse=True)
        return out

    def _read_rollout_messages(
        self,
        file_path: Path,
        include_tools: bool = False,
        include_thinking: bool = False,
        include_system: bool = False,
    ) -> list[MessageEntry]:
        entries: list[MessageEntry] = []
        seen_ids: set[str] = set()
        has_structured_user_items = False

        # 先单次扫描收集全部条目，并记录是否含 item_completed UserMessage
        raw_events = list(iter_jsonl(file_path))
        for obj in raw_events:
            if obj.get("type") == "event_msg":
                p = obj.get("payload") or {}
                pt = p.get("type")
                if pt == "user_message":
                    has_structured_user_items = True
                    break
                if pt == "item_completed":
                    it = p.get("item") or {}
                    if str(it.get("type", "")).lower() == "usermessage":
                        has_structured_user_items = True
                        break

        def _append(
            role: str,
            ts_str: str,
            text: str,
            item_id: str = "",
            extra: dict[str, Any] | None = None,
        ) -> None:
            clean = text.strip()
            if not clean:
                return
            if item_id and item_id in seen_ids:
                return
            if entries and entries[-1].role == role and entries[-1].text == clean:
                if item_id:
                    seen_ids.add(item_id)
                return
            if item_id:
                seen_ids.add(item_id)
            entries.append(
                MessageEntry(
                    index=len(entries),
                    role=role,
                    timestamp=ts_str,
                    text=clean,
                    meta=extra or {},
                )
            )

        for obj in raw_events:
            t = obj.get("type")
            p = obj.get("payload")
            if not isinstance(p, dict):
                continue
            ts_str = format_local_time(obj.get("timestamp"))

            if t == "event_msg":
                pt = p.get("type")
                if pt == "item_completed":
                    item = p.get("item") or {}
                    itype = str(item.get("type") or "")
                    iid = str(item.get("id") or "")
                    ilow = itype.lower()
                    if ilow == "usermessage":
                        txt = _extract_content_text(item.get("content")) or str(item.get("text") or "")
                        _append("user", ts_str, txt, item_id=iid)
                    elif ilow == "agentmessage":
                        txt = str(item.get("text") or "") or _extract_content_text(item.get("content"))
                        extra = {"phase": item["phase"]} if item.get("phase") else {}
                        _append("assistant", ts_str, txt, item_id=iid, extra=extra)
                    elif ilow == "plan":
                        txt = str(item.get("text") or "")
                        _append("assistant", ts_str, txt, item_id=iid, extra={"kind": "plan"})
                elif pt == "user_message":
                    txt = str(p.get("message") or p.get("text") or "")
                    _append("user", ts_str, txt)
                elif pt == "agent_message":
                    txt = str(p.get("message") or p.get("text") or "")
                    _append("assistant", ts_str, txt)
                elif pt == "task_complete":
                    lm = p.get("last_agent_message")
                    if isinstance(lm, str) and lm.strip():
                        _append("assistant", ts_str, lm)

            elif t == "response_item":
                pt = p.get("type")
                iid = str(p.get("id") or "")
                if pt == "message":
                    role = str(p.get("role") or "")
                    txt = _extract_content_text(p.get("content"))
                    if role == "assistant":
                        _append("assistant", ts_str, txt, item_id=iid)
                    elif role == "user":
                        if _is_injected_user_prompt(txt):
                            if include_system:
                                _append("system", ts_str, txt, item_id=iid)
                        elif not has_structured_user_items:
                            _append("user", ts_str, txt, item_id=iid)
                    elif role in ("developer", "system") and include_system:
                        _append("system", ts_str, txt, item_id=iid)
                elif pt in ("custom_tool_call", "function_call") and include_tools:
                    name = p.get("name", "tool")
                    arg_val = p.get("input") if pt == "custom_tool_call" else p.get("arguments")
                    arg_str = arg_val if isinstance(arg_val, str) else _compact_json(arg_val, 400)
                    if len(arg_str) > 500:
                        arg_str = arg_str[:499] + "…"
                    _append("tool", ts_str, f"[tool_call: {name}] {arg_str}", item_id=iid, extra={"tool_name": name})
                elif pt in ("custom_tool_call_output", "function_call_output") and include_tools:
                    out_txt = _extract_content_text(p.get("output"))
                    if len(out_txt) > 800:
                        out_txt = out_txt[:799] + "…"
                    _append("tool", ts_str, f"[tool_output] {out_txt}", item_id=iid)
                elif pt == "reasoning" and include_thinking:
                    summary = p.get("summary")
                    txt = _extract_content_text(summary)
                    if txt:
                        _append("thinking", ts_str, txt, item_id=iid)

        return entries

    def _read_sqlite_messages(
        self,
        thread_id: str,
        include_tools: bool = False,
        include_thinking: bool = False,
        include_system: bool = False,
    ) -> list[MessageEntry]:
        _ = include_system
        if not self.history_db.is_file():
            return []

        allowed_types = ["userMessage", "agentMessage", "plan"]
        if include_tools:
            allowed_types.extend(["commandExecution", "mcpToolCall", "fileChange", "webSearch"])
        if include_thinking:
            allowed_types.append("reasoning")

        placeholders = ", ".join("?" for _ in allowed_types)
        entries: list[MessageEntry] = []

        try:
            with open_sqlite_readonly(self.history_db) as conn:
                rows = conn.execute(
                    f"SELECT item_id, created_at_ms, item_type, item_json "
                    f"FROM thread_items "
                    f"WHERE thread_id = ? AND item_type IN ({placeholders}) "
                    f"ORDER BY rollout_ordinal ASC, created_at_ms ASC",
                    [thread_id, *allowed_types],
                ).fetchall()
        except (sqlite3.Error, OSError):
            return []

        def _append(role: str, ts_str: str, text: str, extra: dict[str, Any] | None = None) -> None:
            clean = text.strip()
            if not clean:
                return
            if entries and entries[-1].role == role and entries[-1].text == clean:
                return
            entries.append(
                MessageEntry(
                    index=len(entries),
                    role=role,
                    timestamp=ts_str,
                    text=clean,
                    meta=extra or {},
                )
            )

        for r in rows:
            itype = str(r["item_type"])
            ts_str = format_local_time(r["created_at_ms"])
            try:
                obj = json.loads(r["item_json"])
            except Exception:
                continue

            if itype == "userMessage":
                txt = _extract_content_text(obj.get("content")) or str(obj.get("text") or "")
                _append("user", ts_str, txt)
            elif itype == "agentMessage":
                txt = str(obj.get("text") or "")
                extra = {"phase": obj["phase"]} if obj.get("phase") else {}
                _append("assistant", ts_str, txt, extra)
            elif itype == "plan":
                txt = str(obj.get("text") or "")
                _append("assistant", ts_str, txt, {"kind": "plan"})
            elif itype == "commandExecution" and include_tools:
                cmd = str(obj.get("command") or "")
                out = str(obj.get("aggregatedOutput") or obj.get("output") or "")
                if len(out) > 600:
                    out = out[:599] + "…"
                body = f"[command] {cmd}" + (f"\n{out}" if out else "")
                _append("tool", ts_str, body, {"tool_name": "commandExecution"})
            elif itype == "mcpToolCall" and include_tools:
                srv = obj.get("server") or ""
                tool = obj.get("tool") or ""
                args = _compact_json(obj.get("arguments"), 300)
                _append("tool", ts_str, f"[mcp: {srv}/{tool}] {args}", {"tool_name": f"{srv}/{tool}"})
            elif itype == "fileChange" and include_tools:
                changes = obj.get("changes") or []
                lines = []
                for ch in changes:
                    if isinstance(ch, dict):
                        kind = ch.get("kind")
                        if isinstance(kind, dict):
                            kind = kind.get("type", "")
                        lines.append(f"- ({kind}) {ch.get('path', '')}")
                if lines:
                    _append("tool", ts_str, "[fileChange]\n" + "\n".join(lines), {"tool_name": "fileChange"})
            elif itype == "webSearch" and include_tools:
                q = obj.get("query") or _compact_json(obj, 200)
                _append("tool", ts_str, f"[webSearch] {q}", {"tool_name": "webSearch"})
            elif itype == "reasoning" and include_thinking:
                parts = []
                for key in ("summary", "content"):
                    val = _extract_content_text(obj.get(key))
                    if val:
                        parts.append(val)
                if parts:
                    _append("thinking", ts_str, "\n".join(parts))

        return entries

    def read_messages(
        self,
        meta: SessionMeta,
        include_tools: bool = False,
        include_thinking: bool = False,
        include_system: bool = False,
    ) -> list[MessageEntry]:
        if meta.source_path:
            p = Path(meta.source_path)
            if p.is_file():
                msgs = self._read_rollout_messages(
                    p,
                    include_tools=include_tools,
                    include_thinking=include_thinking,
                    include_system=include_system,
                )
                if msgs:
                    return msgs
        return self._read_sqlite_messages(
            meta.session_id,
            include_tools=include_tools,
            include_thinking=include_thinking,
            include_system=include_system,
        )

    def prefilter_sqlite_thread_ids(
        self,
        candidate_ids: list[str],
        terms: list[str],
        role: str = "all",
        include_tools: bool = False,
    ) -> set[str] | None:
        """在 thread_history_1.sqlite 中快速预筛含关键词的 thread_id（无法用 LIKE 时返回 None）。"""
        if not candidate_ids or not terms or not self.history_db.is_file():
            return None
        # 含转义敏感字符时退回精确扫描
        for term in terms:
            if any(ch in term for ch in ('"', "\\", "\n", "\r", "%", "_")):
                return None

        if role == "user":
            types = ["userMessage"]
        elif role == "assistant":
            types = ["agentMessage", "plan"]
        else:
            types = ["userMessage", "agentMessage", "plan"]
            if include_tools:
                types.extend(["commandExecution", "mcpToolCall", "fileChange", "webSearch"])

        type_ph = ", ".join("?" for _ in types)
        matched_ids: set[str] = set()

        try:
            with open_sqlite_readonly(self.history_db) as conn:
                # 对每个词单独找命中 thread_id 再取交集（满足 AND 跨消息命中）
                per_term_sets: list[set[str]] = []
                for term in terms:
                    t_hits: set[str] = set()
                    like_pat = f"%{term.lower()}%"
                    for i in range(0, len(candidate_ids), 400):
                        chunk = candidate_ids[i : i + 400]
                        id_ph = ", ".join("?" for _ in chunk)
                        sql = (
                            f"SELECT DISTINCT thread_id FROM thread_items "
                            f"WHERE thread_id IN ({id_ph}) "
                            f"AND item_type IN ({type_ph}) "
                            f"AND LOWER(item_json) LIKE ?"
                        )
                        rows = conn.execute(sql, [*chunk, *types, like_pat]).fetchall()
                        for r in rows:
                            t_hits.add(str(r["thread_id"]))
                    per_term_sets.append(t_hits)
                if per_term_sets:
                    matched_ids = set.intersection(*per_term_sets)
            return matched_ids
        except (sqlite3.Error, OSError):
            return None
