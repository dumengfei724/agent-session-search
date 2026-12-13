"""统一会话检索数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SessionMeta:
    """三家 Agent 统一的会话元数据。"""

    agent: str
    session_id: str
    title: str
    project_path: str
    project_key: str
    workspace_paths: list[str] = field(default_factory=list)
    workspace_keys: list[str] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    updated_ts: float = 0.0
    message_count: int | None = None
    is_subagent: bool = False
    is_archived: bool = False
    source_kind: str = ""
    preview: str = ""
    source_path: str = ""

    @property
    def ref(self) -> str:
        return f"{self.agent}:{self.session_id}"

    def to_dict(self, include_internal: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "ref": self.ref,
            "agent": self.agent,
            "session_id": self.session_id,
            "title": self.title,
            "project_path": self.project_path,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "message_count": self.message_count,
            "is_subagent": self.is_subagent,
            "is_archived": self.is_archived,
            "source_kind": self.source_kind,
            "preview": self.preview,
        }
        if len(self.workspace_paths) > 1:
            data["workspace_paths"] = self.workspace_paths
        if include_internal:
            data["project_key"] = self.project_key
            data["source_path"] = self.source_path
        return data


@dataclass
class MessageEntry:
    """统一会话消息条目。"""

    index: int
    role: str
    timestamp: str
    text: str
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "index": self.index,
            "role": self.role,
            "timestamp": self.timestamp,
            "text": self.text,
        }
        if self.meta:
            data["meta"] = self.meta
        return data


@dataclass
class SearchSnippet:
    """搜索命中片段及消息序号。"""

    message_index: int
    role: str
    timestamp: str
    snippet: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "message_index": self.message_index,
            "role": self.role,
            "timestamp": self.timestamp,
            "snippet": self.snippet,
        }


@dataclass
class SearchHit:
    """单条会话的搜索命中结果。"""

    session: SessionMeta
    match_count: int
    score: float
    title_matched: bool = False
    snippets: list[SearchSnippet] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session": self.session.to_dict(),
            "match_count": self.match_count,
            "score": round(self.score, 3),
            "title_matched": self.title_matched,
            "snippets": [s.to_dict() for s in self.snippets],
        }
