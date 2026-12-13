"""统一跨 Agent 会话检索引擎（列出、搜索、分页读全文）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .models import MessageEntry, SearchHit, SearchSnippet, SessionMeta
from .paths import match_project
from .providers import AntigravityProvider, ClaudeProvider, CodexProvider

ALL_AGENTS = ("claude", "codex", "antigravity")

_AGENT_ALIASES = {
    "claude": "claude",
    "claude-code": "claude",
    "claude_code": "claude",
    "claudecode": "claude",
    "cc": "claude",
    "codex": "codex",
    "openai-codex": "codex",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "ag": "antigravity",
}


def normalize_agents(agents: list[str] | str | None) -> list[str]:
    """规范化 Agent 名称列表，支持常见别名与逗号分隔字符串。"""
    if agents is None:
        return list(ALL_AGENTS)
    raw_list: list[str]
    if isinstance(agents, str):
        raw_list = [x.strip() for x in re.split(r"[,，\s]+", agents) if x.strip()]
    else:
        raw_list = [str(x).strip() for x in agents if str(x).strip()]
    if not raw_list:
        return list(ALL_AGENTS)

    out: list[str] = []
    for item in raw_list:
        low = item.lower()
        if low in ("all", "*"):
            return list(ALL_AGENTS)
        mapped = _AGENT_ALIASES.get(low)
        if not mapped:
            raise ValueError(
                f"不支持的 agent 名称：{item}（可选：claude、codex、antigravity）"
            )
        if mapped not in out:
            out.append(mapped)
    return out


def _make_snippet(text: str, pos: int, match_len: int, radius: int = 80) -> str:
    """围绕命中位置截取单行上下文片段。"""
    start = max(0, pos - radius)
    end = min(len(text), pos + max(match_len, 1) + radius)
    chunk = re.sub(r"\s+", " ", text[start:end]).strip()
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{chunk}{suffix}"


def _find_first_match(text: str, terms: list[str], pattern: re.Pattern[str] | None) -> tuple[int, int]:
    """返回首个命中的 (start, length)；未命中返回 (-1, 0)。"""
    if pattern is not None:
        m = pattern.search(text)
        if m:
            return m.start(), m.end() - m.start()
        return -1, 0
    low = text.lower()
    best_pos = -1
    best_len = 0
    for term in terms:
        idx = low.find(term)
        if idx >= 0 and (best_pos < 0 or idx < best_pos):
            best_pos = idx
            best_len = len(term)
    return best_pos, best_len


class SessionSearchEngine:
    """聚合三家只读 Provider，提供统一列表、检索与分页全文读取。"""

    def __init__(
        self,
        claude_dir: Path | None = None,
        codex_dir: Path | None = None,
        gemini_dir: Path | None = None,
    ) -> None:
        self.providers: dict[str, Any] = {
            "claude": ClaudeProvider(claude_dir),
            "codex": CodexProvider(codex_dir),
            "antigravity": AntigravityProvider(gemini_dir),
        }

    def _collect_sessions(
        self,
        agents: list[str],
        include_subagents: bool = False,
        include_archived: bool = True,
    ) -> list[SessionMeta]:
        all_items: list[SessionMeta] = []
        for name in agents:
            provider = self.providers[name]
            all_items.extend(
                provider.list_sessions(
                    include_subagents=include_subagents,
                    include_archived=include_archived,
                )
            )
        all_items.sort(key=lambda s: s.updated_ts, reverse=True)
        return all_items

    def _filter_by_project(
        self,
        sessions: list[SessionMeta],
        project: str | None,
        all_projects: bool,
        match_mode: str,
        include_unassigned: bool,
    ) -> tuple[list[SessionMeta], int]:
        if all_projects or not project or project.strip() in ("*", "all"):
            return sessions, 0
        matched: list[SessionMeta] = []
        unassigned_skipped = 0
        for s in sessions:
            if not s.workspace_keys:
                if include_unassigned:
                    matched.append(s)
                else:
                    unassigned_skipped += 1
                continue
            if match_project(s.workspace_keys, project, match_mode=match_mode):
                matched.append(s)
        return matched, unassigned_skipped

    def list_projects(
        self,
        agents: list[str] | str | None = None,
        include_subagents: bool = False,
        include_archived: bool = True,
    ) -> dict[str, Any]:
        selected = normalize_agents(agents)
        sessions = self._collect_sessions(
            selected,
            include_subagents=include_subagents,
            include_archived=include_archived,
        )

        grouped: dict[str, dict[str, Any]] = {}
        unassigned_by_agent: dict[str, int] = {a: 0 for a in selected}

        for s in sessions:
            if not s.workspace_keys:
                unassigned_by_agent[s.agent] = unassigned_by_agent.get(s.agent, 0) + 1
                continue
            for disp, key in zip(s.workspace_paths, s.workspace_keys):
                entry = grouped.get(key)
                if entry is None:
                    entry = {
                        "project_path": disp,
                        "project_key": key,
                        "total_sessions": 0,
                        "by_agent": {a: 0 for a in selected},
                        "latest_updated_at": s.updated_at,
                        "_latest_ts": s.updated_ts,
                    }
                    grouped[key] = entry
                entry["total_sessions"] += 1
                entry["by_agent"][s.agent] = entry["by_agent"].get(s.agent, 0) + 1
                if s.updated_ts > entry["_latest_ts"]:
                    entry["_latest_ts"] = s.updated_ts
                    entry["latest_updated_at"] = s.updated_at
                    entry["project_path"] = disp

        projects = sorted(grouped.values(), key=lambda x: x["_latest_ts"], reverse=True)
        for p in projects:
            p.pop("_latest_ts", None)

        return {
            "available_agents": {a: self.providers[a].is_available() for a in ALL_AGENTS},
            "queried_agents": selected,
            "total_projects": len(projects),
            "unassigned_sessions": {
                "total": sum(unassigned_by_agent.values()),
                "by_agent": unassigned_by_agent,
            },
            "projects": projects,
        }

    def list_sessions(
        self,
        project: str | None = None,
        all_projects: bool = False,
        agents: list[str] | str | None = None,
        match_mode: str = "subtree",
        include_subagents: bool = False,
        include_archived: bool = True,
        include_unassigned: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        selected = normalize_agents(agents)
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))

        raw = self._collect_sessions(
            selected,
            include_subagents=include_subagents,
            include_archived=include_archived,
        )
        filtered, unassigned_skipped = self._filter_by_project(
            raw,
            project=project,
            all_projects=all_projects,
            match_mode=match_mode,
            include_unassigned=include_unassigned,
        )

        total = len(filtered)
        page_items = filtered[offset : offset + limit]
        next_offset = offset + len(page_items)
        has_more = next_offset < total

        by_agent_counts = {a: 0 for a in selected}
        for s in filtered:
            by_agent_counts[s.agent] = by_agent_counts.get(s.agent, 0) + 1

        res: dict[str, Any] = {
            "project": None if (all_projects or not project) else project,
            "match_mode": match_mode,
            "agents": selected,
            "total": total,
            "by_agent": by_agent_counts,
            "offset": offset,
            "limit": limit,
            "returned": len(page_items),
            "has_more": has_more,
            "next_offset": next_offset if has_more else None,
            "sessions": [s.to_dict() for s in page_items],
        }
        if unassigned_skipped > 0:
            res["unassigned_skipped"] = unassigned_skipped
        return res

    def search_sessions(
        self,
        query: str,
        project: str | None = None,
        all_projects: bool = False,
        agents: list[str] | str | None = None,
        match_mode: str = "subtree",
        role: str = "all",
        regex: bool = False,
        include_subagents: bool = False,
        include_archived: bool = True,
        include_tools: bool = False,
        include_unassigned: bool = False,
        limit: int = 20,
        offset: int = 0,
        max_snippets_per_session: int = 3,
    ) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            raise ValueError("搜索关键词 query 不能为空")

        selected = normalize_agents(agents)
        role_norm = (role or "all").lower()
        if role_norm not in ("all", "user", "assistant"):
            raise ValueError("role 仅支持 all、user 或 assistant")

        limit = max(1, min(int(limit), 100))
        offset = max(0, int(offset))
        max_snips = max(1, min(int(max_snippets_per_session), 10))

        pattern: re.Pattern[str] | None = None
        terms: list[str] = []
        if regex:
            try:
                pattern = re.compile(q, re.IGNORECASE)
            except re.error as e:
                raise ValueError(f"正则表达式无效：{e}") from e
        else:
            terms = [t.lower() for t in re.split(r"\s+", q) if t]

        raw = self._collect_sessions(
            selected,
            include_subagents=include_subagents,
            include_archived=include_archived,
        )
        candidates, unassigned_skipped = self._filter_by_project(
            raw,
            project=project,
            all_projects=all_projects,
            match_mode=match_mode,
            include_unassigned=include_unassigned,
        )

        # 对 Codex 纯 SQLite 历史线程做快速预筛，避免逐条解析全部历史消息
        codex_sqlite_ids = [
            s.session_id
            for s in candidates
            if s.agent == "codex" and s.source_kind == "sqlite"
        ]
        codex_prefiltered: set[str] | None = None
        if codex_sqlite_ids and not regex:
            codex_provider: CodexProvider = self.providers["codex"]
            codex_prefiltered = codex_provider.prefilter_sqlite_thread_ids(
                codex_sqlite_ids,
                terms=terms,
                role=role_norm,
                include_tools=include_tools,
            )

        hits: list[SearchHit] = []
        for meta in candidates:
            title_blob = f"{meta.title}\n{meta.preview}"
            title_low = title_blob.lower()
            if regex and pattern is not None:
                title_matched = bool(pattern.search(title_blob))
            else:
                title_matched = all(t in title_low for t in terms)

            # 如果 SQLite 预筛已排除且标题也未命中，直接跳过
            if (
                meta.agent == "codex"
                and meta.source_kind == "sqlite"
                and codex_prefiltered is not None
                and meta.session_id not in codex_prefiltered
                and not title_matched
            ):
                continue

            provider = self.providers[meta.agent]
            msgs: list[MessageEntry] = provider.read_messages(
                meta,
                include_tools=include_tools,
                include_thinking=False,
                include_system=False,
            )

            matched_terms_across_session: set[str] = set()
            if not regex:
                for t in terms:
                    if t in title_low:
                        matched_terms_across_session.add(t)

            msg_hits: list[tuple[int, MessageEntry, int, int]] = []  # (priority, msg, pos, len)
            total_matches = 1 if title_matched else 0

            for m in msgs:
                if role_norm != "all" and m.role != role_norm:
                    continue
                if regex and pattern is not None:
                    found = list(pattern.finditer(m.text))
                    if found:
                        total_matches += len(found)
                        first = found[0]
                        msg_hits.append((2, m, first.start(), first.end() - first.start()))
                else:
                    low = m.text.lower()
                    present = [t for t in terms if t in low]
                    if not present:
                        continue
                    matched_terms_across_session.update(present)
                    cnt = sum(low.count(t) for t in present)
                    total_matches += cnt
                    pos, mlen = _find_first_match(m.text, present, None)
                    priority = 2 if len(present) == len(terms) else 1
                    msg_hits.append((priority, m, pos, mlen))

            if regex:
                if total_matches == 0:
                    continue
            else:
                if len(matched_terms_across_session) < len(terms):
                    continue

            # 优先展示单条消息命中全部关键词的片段，其次按顺序取前 max_snips 条
            msg_hits.sort(key=lambda x: (-x[0], x[1].index))
            snippets = [
                SearchSnippet(
                    message_index=m.index,
                    role=m.role,
                    timestamp=m.timestamp,
                    snippet=_make_snippet(m.text, pos, mlen),
                )
                for _, m, pos, mlen in msg_hits[:max_snips]
            ]

            has_full_single = any(p == 2 for p, _, _, _ in msg_hits)
            score = float(total_matches) + (5.0 if title_matched else 0.0) + (3.0 if has_full_single else 0.0)
            hits.append(
                SearchHit(
                    session=meta,
                    match_count=total_matches,
                    score=score,
                    title_matched=title_matched,
                    snippets=snippets,
                )
            )

        hits.sort(key=lambda h: (h.score, h.session.updated_ts), reverse=True)
        total = len(hits)
        page_hits = hits[offset : offset + limit]
        next_offset = offset + len(page_hits)
        has_more = next_offset < total

        res: dict[str, Any] = {
            "query": q,
            "regex": regex,
            "role": role_norm,
            "project": None if (all_projects or not project) else project,
            "match_mode": match_mode,
            "agents": selected,
            "total_hits": total,
            "offset": offset,
            "limit": limit,
            "returned": len(page_hits),
            "has_more": has_more,
            "next_offset": next_offset if has_more else None,
            "hits": [h.to_dict() for h in page_hits],
        }
        if unassigned_skipped > 0:
            res["unassigned_skipped"] = unassigned_skipped
        return res

    def _resolve_session(
        self,
        ref: str | None = None,
        agent: str | None = None,
        session_id: str | None = None,
    ) -> SessionMeta:
        target_agent = agent
        target_id = session_id

        if ref:
            s = ref.strip()
            if ":" in s:
                left, right = s.split(":", 1)
                if left.lower() in _AGENT_ALIASES:
                    target_agent = _AGENT_ALIASES[left.lower()]
                    target_id = right.strip()
                else:
                    target_id = s
            else:
                target_id = s

        if not target_id:
            raise ValueError("必须提供会话标识 ref（如 'codex:01234567...'）或 session_id")

        agents = normalize_agents([target_agent]) if target_agent else list(ALL_AGENTS)
        all_sessions = self._collect_sessions(
            agents,
            include_subagents=True,
            include_archived=True,
        )

        # 1. 精确匹配
        exact = [s for s in all_sessions if s.session_id == target_id]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            refs = ", ".join(s.ref for s in exact[:5])
            raise ValueError(f"session_id 在多个 agent 中重复，请指定完整 ref：{refs}")

        # 2. 唯一前缀匹配（不区分大小写）
        low_id = target_id.lower()
        prefix_matches = [s for s in all_sessions if s.session_id.lower().startswith(low_id)]
        if len(prefix_matches) == 1:
            return prefix_matches[0]
        if len(prefix_matches) > 1:
            refs = ", ".join(s.ref for s in prefix_matches[:5])
            raise ValueError(f"会话前缀 '{target_id}' 匹配到多条记录，请提供更长 ID：{refs}")

        raise ValueError(f"未找到会话：{ref or target_id}")

    def read_session(
        self,
        ref: str | None = None,
        agent: str | None = None,
        session_id: str | None = None,
        offset: int = 0,
        limit: int = 20,
        from_end: bool = False,
        max_chars: int = 16000,
        max_message_chars: int = 12000,
        char_offset: int = 0,
        include_tools: bool = False,
        include_thinking: bool = False,
        include_system: bool = False,
        roles: list[str] | str | None = None,
    ) -> dict[str, Any]:
        meta = self._resolve_session(ref=ref, agent=agent, session_id=session_id)
        provider = self.providers[meta.agent]
        raw_messages: list[MessageEntry] = provider.read_messages(
            meta,
            include_tools=include_tools,
            include_thinking=include_thinking,
            include_system=include_system,
        )

        # 角色过滤并重新编号，保证返回 index 与分页 offset 严格一致
        role_set: set[str] | None = None
        if roles:
            if isinstance(roles, str):
                role_set = {x.strip().lower() for x in re.split(r"[,，\s]+", roles) if x.strip()}
            else:
                role_set = {str(x).strip().lower() for x in roles if str(x).strip()}

        messages: list[MessageEntry] = []
        for m in raw_messages:
            if role_set is not None and m.role.lower() not in role_set:
                continue
            messages.append(
                MessageEntry(
                    index=len(messages),
                    role=m.role,
                    timestamp=m.timestamp,
                    text=m.text,
                    meta=m.meta,
                )
            )

        total = len(messages)
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        max_chars = max(0, int(max_chars))
        max_message_chars = max(0, int(max_message_chars))
        char_offset = max(0, int(char_offset))

        if from_end:
            end_idx = max(0, total - offset)
            start_idx = max(0, end_idx - limit)
        else:
            start_idx = min(offset, total)
            end_idx = min(start_idx + limit, total)

        selected_slice = messages[start_idx:end_idx]

        # 按 max_chars 预算切片（至少返回 1 条消息）与单条超长消息 char_offset 无损续读
        page_out: list[dict[str, Any]] = []
        truncated_info: list[dict[str, Any]] = []
        used_chars = 0

        for pos_in_page, msg in enumerate(selected_slice):
            full_text = msg.text
            total_len = len(full_text)
            c_start = char_offset if pos_in_page == 0 else 0
            if c_start > total_len:
                c_start = total_len

            if max_message_chars > 0 and (total_len - c_start) > max_message_chars:
                shown_text = full_text[c_start : c_start + max_message_chars]
                c_end = c_start + len(shown_text)
                clipped = True
            else:
                shown_text = full_text[c_start:]
                c_end = total_len
                clipped = c_start > 0

            if max_chars > 0 and page_out and (used_chars + len(shown_text) > max_chars):
                break

            item_dict = msg.to_dict()
            item_dict["text"] = shown_text
            if clipped:
                trunc_meta = {
                    "index": msg.index,
                    "total_chars": total_len,
                    "shown_range": [c_start, c_end],
                    "has_more_chars": c_end < total_len,
                    "next_char_offset": c_end if c_end < total_len else None,
                }
                item_dict["text_slice"] = trunc_meta
                truncated_info.append(trunc_meta)

            page_out.append(item_dict)
            used_chars += len(shown_text)

        actual_end = start_idx + len(page_out)
        has_more = actual_end < total
        has_prev = start_idx > 0
        prev_offset = max(0, start_idx - limit) if has_prev else None

        res: dict[str, Any] = {
            "session": meta.to_dict(),
            "total_messages": total,
            "offset": start_idx,
            "limit": limit,
            "returned_count": len(page_out),
            "returned_range": [start_idx, actual_end],
            "chars_returned": used_chars,
            "has_more": has_more,
            "next_offset": actual_end if has_more else None,
            "has_prev": has_prev,
            "prev_offset": prev_offset,
            "messages": page_out,
        }
        if truncated_info:
            res["truncated_messages"] = truncated_info
        return res
