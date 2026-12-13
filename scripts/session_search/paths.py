"""跨平台与 URI 项目路径规范化与匹配工具（纯字符串处理，不联网）。"""

from __future__ import annotations

import os
import re
from urllib.parse import unquote, urlparse

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_LEADING_SLASH_DRIVE_RE = re.compile(r"^/([A-Za-z]:)")


def _strip_extended_prefix(path: str) -> str:
    """去除 Windows 长路径前缀 \\\\?\\ 与 \\\\?\\UNC\\。"""
    s = path
    if s.startswith("\\\\?\\UNC\\") or s.startswith("//?/UNC/"):
        return "\\\\" + s[8:]
    if s.startswith("\\\\?\\") or s.startswith("//?/"):
        return s[4:]
    return s


def _decode_file_uri(raw: str) -> str:
    """把 file:/// URI 解码为本地路径字符串。"""
    try:
        parsed = urlparse(raw)
        decoded = unquote(parsed.path or "")
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            decoded = f"//{parsed.netloc}{decoded}"
        else:
            m = _LEADING_SLASH_DRIVE_RE.match(decoded)
            if m:
                decoded = decoded[1:]
        return decoded
    except Exception:
        return raw


def clean_display_path(raw: str | None) -> str:
    """清洗为易读的本地展示路径（保留原始中文与大小写，Windows 统一反斜杠）。"""
    if not raw:
        return ""
    s = str(raw).strip().strip('"').strip("'")
    if not s:
        return ""
    if s.lower().startswith("file://"):
        s = _decode_file_uri(s)
    s = _strip_extended_prefix(s)

    # 统一分隔符便于清理尾斜杠
    is_unc = s.startswith("\\\\") or s.startswith("//")
    if is_unc:
        body = s.lstrip("\\/").replace("/", "\\")
        body = re.sub(r"\\+", r"\\", body).rstrip("\\")
        return "\\\\" + body if body else ""

    if _WIN_DRIVE_RE.match(s):
        s = s[0].upper() + s[1:]
        s = s.replace("/", "\\")
        s = re.sub(r"\\+", r"\\", s)
        if len(s) > 3:
            s = s.rstrip("\\")
        return s

    # POSIX 路径或相对名称
    s = re.sub(r"/+", "/", s)
    if len(s) > 1:
        s = s.rstrip("/")
    return s


def normalize_path_key(raw: str | None) -> str:
    """生成跨 Agent 比对用的规范化路径键（小写盘符与全路径、正斜杠、无尾斜杠）。"""
    disp = clean_display_path(raw)
    if not disp:
        return ""
    is_unc = disp.startswith("\\\\")
    s = disp.replace("\\", "/")
    if is_unc:
        body = re.sub(r"/+", "/", s[2:]).rstrip("/")
        return ("//" + body).lower()
    s = re.sub(r"/+", "/", s)
    if _WIN_DRIVE_RE.match(s):
        if len(s) > 3:
            s = s.rstrip("/")
        elif len(s) == 2:
            s = s + "/"
    elif len(s) > 1:
        s = s.rstrip("/")
    return s.lower()


def is_bare_project_name(raw: str) -> bool:
    """判断用户输入是否为无路径分隔符的裸项目名（如 'my-project' 或 '示例项目'）。"""
    s = raw.strip().strip('"').strip("'")
    if not s:
        return False
    if s.lower().startswith("file://"):
        return False
    if _WIN_DRIVE_RE.match(s):
        return False
    return ("/" not in s) and ("\\" not in s)


def _subtree_match(candidate_key: str, target_key: str) -> bool:
    if not candidate_key or not target_key:
        return False
    if candidate_key == target_key:
        return True
    prefix = target_key.rstrip("/") + "/"
    return candidate_key.startswith(prefix)


def match_project(
    candidate_keys: list[str],
    query_project: str | None,
    match_mode: str = "subtree",
) -> bool:
    """判断一组候选工作区路径键是否匹配查询项目。"""
    if not query_project or query_project.strip() in ("*", "all"):
        return True
    q_raw = query_project.strip()
    mode = (match_mode or "subtree").lower()
    valid_keys = [k for k in candidate_keys if k]
    if not valid_keys:
        return False

    # 如果用户输入的是裸项目名且未显式要求 exact，则按末级目录名或子串匹配
    if mode != "exact" and is_bare_project_name(q_raw):
        q_low = q_raw.lower()
        for k in valid_keys:
            base = k.rstrip("/").rsplit("/", 1)[-1]
            if base == q_low or q_low in k:
                return True
        return False

    if mode == "fuzzy":
        q_norm = normalize_path_key(q_raw)
        q_low = q_raw.replace("\\", "/").lower()
        return any((q_norm and q_norm in k) or (q_low in k) for k in valid_keys)

    # 若输入是相对路径（如 "."），先解析为绝对路径
    if not _WIN_DRIVE_RE.match(q_raw) and not q_raw.startswith(("/", "\\", "file://")):
        q_key = normalize_path_key(os.path.abspath(q_raw))
    else:
        q_key = normalize_path_key(q_raw)

    if mode == "exact":
        return any(k == q_key for k in valid_keys)

    # 默认 subtree：匹配该项目目录及其子目录
    return any(_subtree_match(k, q_key) for k in valid_keys)
