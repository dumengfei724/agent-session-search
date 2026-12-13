"""Claude Code 本地会话只读解析器（~/.claude/projects 与 ~/.claude/history.jsonl）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..models import MessageEntry, SessionMeta
from ..paths import clean_display_path, normalize_path_key
from ..readonly_io import format_local_time, iter_jsonl, make_preview, parse_timestamp


def _compact_json(obj: Any, limit: int = 300) -> str:
    try:
        s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        s = str(obj)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _extract_tool_result_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(p for p in parts if p).strip()
    if content is None:
        return ""
    return _compact_json(content, 500)


class ClaudeProvider:
    """读取 ~/.claude/projects/**/*.jsonl 与 ~/.claude/history.jsonl。"""

    name = "claude"

    def __init__(self, base_dir: Path | None = None) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else (Path.home() / ".claude")

    @property
    def projects_dir(self) -> Path:
        return self.base_dir / "projects"

    @property
    def history_file(self) -> Path:
        return self.base_dir / "history.jsonl"

    def is_available(self) -> bool:
        return self.projects_dir.is_dir()

    def _load_history_map(self) -> dict[str, dict[str, Any]]:
        """从 history.jsonl 提取 sessionId -> {project, display, timestamp} 补充映射。"""
        mapping: dict[str, dict[str, Any]] = {}
        if not self.history_file.is_file():
            return mapping
        for obj in iter_jsonl(self.history_file):
            sid = obj.get("sessionId")
            if not sid:
                continue
            rec = mapping.get(sid)
            ts = parse_timestamp(obj.get("timestamp"))
            if rec is None:
                mapping[sid] = {
                    "project": obj.get("project") or "",
                    "display": obj.get("display") or "",
                    "timestamp": ts,
                }
            else:
                if obj.get("project") and not rec["project"]:
                    rec["project"] = obj["project"]
                if ts > rec["timestamp"]:
                    rec["timestamp"] = ts
        return mapping

    def _session_id_for_file(self, path: Path) -> tuple[str, bool]:
        """计算唯一会话 ID，并判断是否属于 subagents 目录。"""
        is_sub = "subagents" in path.parts
        if is_sub:
            # 路径通常为 projects/<proj>/<parent_uuid>/subagents/<agent_id>.jsonl
            try:
                parent_id = path.parent.parent.name
                return f"{parent_id}/{path.stem}", True
            except Exception:
                return path.stem, True
        return path.stem, False

    def _scan_file_meta(
        self,
        file_path: Path,
        history_map: dict[str, dict[str, Any]],
    ) -> SessionMeta | None:
        sid, is_sub_path = self._session_id_for_file(file_path)
        cwd = ""
        custom_title = ""
        ai_title = ""
        summary_title = ""
        first_user_text = ""
        last_user_text = ""
        created_ts = 0.0
        updated_ts = 0.0
        msg_count = 0
        is_sidechain = False
        saw_any_msg = False

        for obj in iter_jsonl(file_path):
            t = obj.get("type")
            if not cwd and obj.get("cwd"):
                cwd = str(obj["cwd"])
            ts = parse_timestamp(obj.get("timestamp"))
            if ts > 0:
                if created_ts <= 0 or ts < created_ts:
                    created_ts = ts
                if ts > updated_ts:
                    updated_ts = ts

            if t == "custom-title" and obj.get("customTitle"):
                custom_title = str(obj["customTitle"]).strip()
            elif t == "ai-title" and obj.get("aiTitle"):
                ai_title = str(obj["aiTitle"]).strip()
            elif t == "summary" and obj.get("summary"):
                summary_title = str(obj["summary"]).strip()
            elif t == "user":
                if obj.get("isMeta"):
                    continue
                if not saw_any_msg and obj.get("isSidechain"):
                    is_sidechain = True
                saw_any_msg = True
                msg = obj.get("message") or {}
                txt = self._extract_user_text(msg.get("content"))
                if txt:
                    msg_count += 1
                    if not first_user_text:
                        first_user_text = txt
                    last_user_text = txt
            elif t == "assistant":
                if not saw_any_msg and obj.get("isSidechain"):
                    is_sidechain = True
                saw_any_msg = True
                msg = obj.get("message") or {}
                txt = self._extract_assistant_text(msg.get("content"))
                if txt:
                    msg_count += 1

        # 跳过没有任何可见对话内容的空壳文件
        if msg_count == 0 and not (custom_title or ai_title or summary_title):
            return None

        hist = history_map.get(sid) or history_map.get(file_path.stem)
        if not cwd and hist and hist.get("project"):
            cwd = str(hist["project"])

        try:
            st = file_path.stat()
            if st.st_mtime > updated_ts:
                updated_ts = st.st_mtime
            if created_ts <= 0:
                created_ts = st.st_mtime
        except OSError:
            pass

        title = (
            custom_title
            or ai_title
            or summary_title
            or make_preview(first_user_text, 80)
            or (make_preview(hist.get("display"), 80) if hist else "")
            or sid[:16]
        )
        preview = make_preview(last_user_text or first_user_text, 120)
        disp_path = clean_display_path(cwd)
        path_key = normalize_path_key(cwd)

        return SessionMeta(
            agent=self.name,
            session_id=sid,
            title=title,
            project_path=disp_path,
            project_key=path_key,
            workspace_paths=[disp_path] if disp_path else [],
            workspace_keys=[path_key] if path_key else [],
            created_at=format_local_time(created_ts),
            updated_at=format_local_time(updated_ts),
            updated_ts=updated_ts,
            message_count=msg_count,
            is_subagent=is_sub_path or is_sidechain,
            is_archived=False,
            source_kind="jsonl",
            preview=preview,
            source_path=str(file_path),
        )

    @staticmethod
    def _extract_user_text(content: Any) -> str:
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts: list[str] = []
            for b in content:
                if isinstance(b, dict) and b.get("type") == "text" and b.get("text"):
                    parts.append(str(b["text"]))
            return "\n".join(parts).strip()
        return ""

    @staticmethod
    def _extract_assistant_text(content: Any) -> str:
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts: list[str] = []
            for b in content:
                if isinstance(b, dict) and b.get("type") == "text" and b.get("text"):
                    parts.append(str(b["text"]))
            return "\n".join(parts).strip()
        return ""

    def list_sessions(
        self,
        include_subagents: bool = False,
        include_archived: bool = True,
    ) -> list[SessionMeta]:
        _ = include_archived
        if not self.projects_dir.is_dir():
            return []
        history_map = self._load_history_map()
        sessions: list[SessionMeta] = []
        for file_path in self.projects_dir.rglob("*.jsonl"):
            if not include_subagents and "subagents" in file_path.parts:
                continue
            meta = self._scan_file_meta(file_path, history_map)
            if meta is None:
                continue
            if not include_subagents and meta.is_subagent:
                continue
            sessions.append(meta)
        sessions.sort(key=lambda s: s.updated_ts, reverse=True)
        return sessions

    def read_messages(
        self,
        meta: SessionMeta,
        include_tools: bool = False,
        include_thinking: bool = False,
        include_system: bool = False,
    ) -> list[MessageEntry]:
        file_path = Path(meta.source_path)
        if not file_path.is_file():
            return []

        entries: list[MessageEntry] = []

        def _append(role: str, ts_str: str, text: str, extra: dict[str, Any] | None = None) -> None:
            clean = text.strip()
            if not clean:
                return
            # 防止流式重试产生连续完全相同消息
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

        for obj in iter_jsonl(file_path):
            t = obj.get("type")
            ts_str = format_local_time(obj.get("timestamp"))

            if t == "user":
                if obj.get("isMeta"):
                    if include_system:
                        raw = self._extract_user_text((obj.get("message") or {}).get("content"))
                        _append("system", ts_str, raw, {"kind": "meta_user"})
                    continue
                content = (obj.get("message") or {}).get("content")
                if isinstance(content, str):
                    _append("user", ts_str, content)
                elif isinstance(content, list):
                    text_parts: list[str] = []
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        bt = block.get("type")
                        if bt == "text" and block.get("text"):
                            text_parts.append(str(block["text"]))
                        elif bt == "tool_result" and include_tools:
                            res_txt = _extract_tool_result_text(block.get("content"))
                            if res_txt:
                                tid = block.get("tool_use_id", "")
                                _append(
                                    "tool",
                                    ts_str,
                                    f"[tool_result] {res_txt}",
                                    {"tool_use_id": tid} if tid else {},
                                )
                    if text_parts:
                        _append("user", ts_str, "\n".join(text_parts))

            elif t == "assistant":
                msg = obj.get("message") or {}
                content = msg.get("content")
                model = msg.get("model") or obj.get("requestedModel") or ""
                extra_base = {"model": model} if model else {}
                if isinstance(content, str):
                    _append("assistant", ts_str, content, extra_base)
                elif isinstance(content, list):
                    text_parts = []
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        bt = block.get("type")
                        if bt == "thinking" and include_thinking:
                            th = block.get("thinking") or block.get("text") or ""
                            if th:
                                _append("thinking", ts_str, str(th), extra_base)
                        elif bt == "text" and block.get("text"):
                            text_parts.append(str(block["text"]))
                        elif bt == "tool_use" and include_tools:
                            tname = block.get("name", "unknown")
                            tinp = _compact_json(block.get("input", {}), 400)
                            _append(
                                "tool",
                                ts_str,
                                f"[tool_use: {tname}] {tinp}",
                                {"tool_name": tname},
                            )
                    if text_parts:
                        _append("assistant", ts_str, "\n".join(text_parts), extra_base)

            elif t == "system" and include_system:
                sys_txt = obj.get("content") or ""
                if isinstance(sys_txt, str) and sys_txt.strip():
                    _append("system", ts_str, sys_txt, {"subtype": obj.get("subtype", "")})

        return entries
