"""本地只读统一 Agent 会话检索核心包。"""

__version__ = "1.0.0"

from .engine import SessionSearchEngine
from .models import MessageEntry, SearchHit, SearchSnippet, SessionMeta

__all__ = [
    "__version__",
    "SessionSearchEngine",
    "SessionMeta",
    "MessageEntry",
    "SearchHit",
    "SearchSnippet",
]
