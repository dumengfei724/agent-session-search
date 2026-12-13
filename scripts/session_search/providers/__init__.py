"""三家 Agent 会话只读解析器注册表。"""

from .antigravity import AntigravityProvider
from .claude import ClaudeProvider
from .codex import CodexProvider

__all__ = ["ClaudeProvider", "CodexProvider", "AntigravityProvider"]
