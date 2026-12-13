"""Antigravity 本地会话只读解析器（conversation_summaries.db + brain/*/transcript_full.jsonl）。"""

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
    sqlite_table_columns,
)

_PBTXT_TITLE_RE = re.compile(r'title:\s*"((?:[^"\\]|\\.)*)"')
_OCTAL_OR_ESC_RE = re.compile(r"\\([0-7]{3}|[nrt\"'\\])")
_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_ADDITIONAL_META_RE = re.compile(r"\n?<ADDITIONAL_METADATA>.*$", re.DOTALL)
_UUID_LIKE_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


def _decode_pbtxt_string(raw: str) -> str:
    """解码 protobuf 文本格式字符串（兼容纯 UTF-8 与八进制转义序列）。"""
    if "\\" not in raw:
        return raw.strip()
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        if raw[i] == "\\" and i + 1 < n:
            nxt = raw[i + 1]
            if nxt in "01234567" and i + 3 < n and all(c in "01234567" for c in raw[i + 1 : i + 4]):
                out.append(int(raw[i + 1 : i + 4], 8))
                i += 4
                continue
            esc_map = {"n": b"\n", "r": b"\r", "t": b"\t", '"': b'"', "'": b"'", "\\": b"\\"}
            if nxt in esc_map:
                out.extend(esc_map[nxt])
                i += 2
                continue
        out.extend(raw[i].encode("utf-8"))
        i += 1
    return out.decode("utf-8", errors="replace").strip()


def _unwrap_user_input(raw: str) -> str:
    """剥离 Antigravity USER_INPUT 外层的 <USER_REQUEST> 与 <ADDITIONAL_METADATA>。"""
    if not raw:
        return ""
    m = _USER_REQUEST_RE.search(raw)
    if m:
        return m.group(1).strip()
    cleaned = _ADDITIONAL_META_RE.sub("", raw)
    return cleaned.strip()


def _parse_workspace_uris(raw_uris: str | None) -> list[str]:
    if not raw_uris:
        return []
    raw_uris = raw_uris.strip()
    if not raw_uris:
        return []
    try:
        arr = json.loads(raw_uris)
        if isinstance(arr, list):
            return [str(x) for x in arr if x]
    except Exception:
        pass
    if raw_uris.startswith("file://"):
        return [raw_uris]
    return []


class AntigravityProvider:
    """读取 ~/.gemini/antigravity 与 ~/.gemini/config/projects。"""

    name = "antigravity"

    def __init__(self, base_dir: Path | None = None) -> None:
        # base_dir 默认指向 ~/.gemini，同时可访问 antigravity/ 与 config/projects/
        self.base_dir = Path(base_dir) if base_dir is not None else (Path.home() / ".gemini")

    @property
    def ag_dir(self) -> Path:
        return self.base_dir / "antigravity"

    @property
    def brain_dir(self) -> Path:
        return self.ag_dir / "brain"

    @property
    def summaries_db(self) -> Path:
        return self.ag_dir / "conversation_summaries.db"

    @property
    def annotations_dir(self) -> Path:
        return self.ag_dir / "annotations"

    @property
    def projects_config_dir(self) -> Path:
        return self.base_dir / "config" / "projects"

    def is_available(self) -> bool:
        return self.summaries_db.is_file() or self.brain_dir.is_dir()

    def _load_project_paths(self) -> dict[str, list[str]]:
        """从 ~/.gemini/config/projects/*.json 建立 project_id -> [folderUri] 映射。"""
        mapping: dict[str, list[str]] = {}
        if not self.projects_config_dir.is_dir():
            return mapping
        for f in self.projects_config_dir.glob("*.json"):
            try:
                obj = json.loads(f.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                continue
            pid = str(obj.get("id") or f.stem)
            res = (obj.get("projectResources") or {}).get("resources") or []
            uris = [str(item["folderUri"]) for item in res if isinstance(item, dict) and item.get("folderUri")]
            if uris:
                mapping[pid] = uris
        return mapping

    def _load_annotation_titles(self) -> dict[str, str]:
        """从 annotations/*.pbtxt 读取用户可见标题。"""
        titles: dict[str, str] = {}
        if not self.annotations_dir.is_dir():
            return titles
        for f in self.annotations_dir.glob("*.pbtxt"):
            try:
                txt = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            m = _PBTXT_TITLE_RE.search(txt)
            if m:
                decoded = _decode_pbtxt_string(m.group(1))
                if decoded:
                    titles[f.stem] = decoded
        return titles

    def _transcript_path(self, conv_id: str) -> Path | None:
        logs = self.brain_dir / conv_id / ".system_generated" / "logs"
        full = logs / "transcript_full.jsonl"
        if full.is_file():
            return full
        compact = logs / "transcript.jsonl"
        if compact.is_file():
            return compact
        return None

    def _dedup_workspaces(self, raw_uris: list[str]) -> tuple[list[str], list[str]]:
        paths: list[str] = []
        keys: list[str] = []
        seen: set[str] = set()
        for uri in raw_uris:
            disp = clean_display_path(uri)
            key = normalize_path_key(uri)
            if key and key not in seen:
                seen.add(key)
                paths.append(disp)
                keys.append(key)
        return paths, keys

    def list_sessions(
        self,
        include_subagents: bool = False,
        include_archived: bool = True,
    ) -> list[SessionMeta]:
        _ = include_archived
        project_map = self._load_project_paths()
        ann_titles = self._load_annotation_titles()
        sessions_by_id: dict[str, SessionMeta] = {}

        # 1. 从 conversation_summaries.db 读取全部会话元数据（支持活跃 WAL 零写入快照）
        if self.summaries_db.is_file():
            try:
                with open_sqlite_readonly(self.summaries_db) as conn:
                    cols = sqlite_table_columns(conn, "conversation_summaries")
                    if "conversation_id" in cols:
                        wanted = [
                            c
                            for c in (
                                "conversation_id",
                                "title",
                                "preview",
                                "step_count",
                                "last_modified_time",
                                "last_user_input_time",
                                "workspace_uris",
                                "project_id",
                                "parent_conversation_id",
                                "nesting_depth",
                            )
                            if c in cols
                        ]
                        for row in conn.execute(f"SELECT {', '.join(wanted)} FROM conversation_summaries"):
                            d = dict(row)
                            cid = str(d["conversation_id"])
                            is_sub = bool(d.get("parent_conversation_id")) or int(d.get("nesting_depth") or 0) > 0
                            if not include_subagents and is_sub:
                                continue

                            raw_uris = _parse_workspace_uris(d.get("workspace_uris"))
                            pid = str(d.get("project_id") or "")
                            if pid and pid in project_map:
                                raw_uris.extend(project_map[pid])
                            ws_paths, ws_keys = self._dedup_workspaces(raw_uris)

                            tpath = self._transcript_path(cid)
                            updated_ts = parse_timestamp(d.get("last_modified_time"))
                            if tpath is not None:
                                try:
                                    updated_ts = max(updated_ts, tpath.stat().st_mtime)
                                except OSError:
                                    pass
                            created_ts = parse_timestamp(d.get("last_user_input_time")) or updated_ts

                            title = ann_titles.get(cid) or (d.get("title") or "").strip() or cid[:16]
                            preview = make_preview(d.get("preview") or title, 120)

                            sessions_by_id[cid] = SessionMeta(
                                agent=self.name,
                                session_id=cid,
                                title=title,
                                project_path=ws_paths[0] if ws_paths else "",
                                project_key=ws_keys[0] if ws_keys else "",
                                workspace_paths=ws_paths,
                                workspace_keys=ws_keys,
                                created_at=format_local_time(created_ts),
                                updated_at=format_local_time(updated_ts),
                                updated_ts=updated_ts,
                                message_count=int(d.get("step_count")) if d.get("step_count") is not None else None,
                                is_subagent=is_sub,
                                is_archived=False,
                                source_kind="transcript_jsonl" if tpath else "fts_fallback",
                                preview=preview,
                                source_path=str(tpath) if tpath else "",
                            )
            except (sqlite3.Error, OSError):
                pass

        # 2. 扫描 brain/<uuid>/，补充尚未刷盘到 summaries.db 的实时新会话
        if self.brain_dir.is_dir():
            for d in self.brain_dir.iterdir():
                if not d.is_dir():
                    continue
                cid = d.name
                if cid in sessions_by_id:
                    continue
                tpath = self._transcript_path(cid)
                if tpath is None:
                    continue
                if not _UUID_LIKE_RE.match(cid):
                    continue
                first_user = ""
                created_ts = 0.0
                for obj in iter_jsonl(tpath):
                    ts = parse_timestamp(obj.get("created_at"))
                    if ts > 0 and created_ts <= 0:
                        created_ts = ts
                    if obj.get("type") == "USER_INPUT":
                        first_user = _unwrap_user_input(str(obj.get("content") or ""))
                        if first_user:
                            break
                try:
                    mtime = tpath.stat().st_mtime
                except OSError:
                    mtime = created_ts
                title = ann_titles.get(cid) or make_preview(first_user, 80) or cid[:16]
                sessions_by_id[cid] = SessionMeta(
                    agent=self.name,
                    session_id=cid,
                    title=title,
                    project_path="",
                    project_key="",
                    workspace_paths=[],
                    workspace_keys=[],
                    created_at=format_local_time(created_ts or mtime),
                    updated_at=format_local_time(mtime),
                    updated_ts=mtime,
                    message_count=None,
                    is_subagent=False,
                    is_archived=False,
                    source_kind="transcript_jsonl",
                    preview=make_preview(first_user or title, 120),
                    source_path=str(tpath),
                )

        out = list(sessions_by_id.values())
        out.sort(key=lambda s: s.updated_ts, reverse=True)
        return out

    def _read_fts_fallback(self, conv_id: str, fallback_time: str) -> list[MessageEntry]:
        if not self.summaries_db.is_file():
            return []
        entries: list[MessageEntry] = []
        try:
            with open_sqlite_readonly(self.summaries_db) as conn:
                rows = conn.execute(
                    "SELECT chunk_index, user_body, agent_body, last_modified_time "
                    "FROM conversations_fts "
                    "WHERE conversation_id = ? AND chunk_index >= 0 "
                    "ORDER BY chunk_index ASC",
                    (conv_id,),
                ).fetchall()
        except (sqlite3.Error, OSError):
            return []

        for r in rows:
            ts = format_local_time(r["last_modified_time"]) or fallback_time
            ub = str(r["user_body"] or "").strip()
            ab = str(r["agent_body"] or "").strip()
            if ub:
                entries.append(MessageEntry(index=len(entries), role="user", timestamp=ts, text=ub))
            if ab:
                entries.append(MessageEntry(index=len(entries), role="assistant", timestamp=ts, text=ab))
        return entries

    def read_messages(
        self,
        meta: SessionMeta,
        include_tools: bool = False,
        include_thinking: bool = False,
        include_system: bool = False,
    ) -> list[MessageEntry]:
        tpath = Path(meta.source_path) if meta.source_path else self._transcript_path(meta.session_id)
        if tpath is None or not tpath.is_file():
            return self._read_fts_fallback(meta.session_id, meta.updated_at)

        entries: list[MessageEntry] = []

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

        for obj in iter_jsonl(tpath):
            stype = str(obj.get("type") or "")
            ts_str = format_local_time(obj.get("created_at"))
            step_idx = obj.get("step_index")

            if stype == "USER_INPUT":
                txt = _unwrap_user_input(str(obj.get("content") or ""))
                extra = {"step_index": step_idx} if step_idx is not None else {}
                _append("user", ts_str, txt, extra)

            elif stype == "PLANNER_RESPONSE":
                model = obj.get("model") or ""
                base_extra: dict[str, Any] = {}
                if model:
                    base_extra["model"] = model
                if step_idx is not None:
                    base_extra["step_index"] = step_idx

                if include_thinking and obj.get("thinking"):
                    _append("thinking", ts_str, str(obj["thinking"]), base_extra)

                content = obj.get("content")
                if isinstance(content, str) and content.strip():
                    _append("assistant", ts_str, content, base_extra)

                if include_tools and obj.get("tool_calls"):
                    tc = obj["tool_calls"]
                    tc_str = tc if isinstance(tc, str) else json.dumps(tc, ensure_ascii=False)
                    if len(tc_str) > 800:
                        tc_str = tc_str[:799] + "…"
                    _append("tool", ts_str, f"[tool_calls] {tc_str}", base_extra)

            elif stype == "GENERIC" and include_tools:
                txt = str(obj.get("content") or "").strip()
                if len(txt) > 800:
                    txt = txt[:799] + "…"
                if txt:
                    extra = {"step_index": step_idx} if step_idx is not None else {}
                    _append("tool", ts_str, f"[tool_output] {txt}", extra)

            elif stype in ("ERROR_MESSAGE", "SYSTEM_MESSAGE", "CHECKPOINT") and include_system:
                txt = str(obj.get("content") or obj.get("error") or "").strip()
                if txt:
                    extra = {"type": stype}
                    if step_idx is not None:
                        extra["step_index"] = step_idx
                    _append("system", ts_str, txt, extra)

        return entries
