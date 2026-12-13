"""严格只读本地文件与 SQLite WAL 安全读取工具（零写入、零联网）。"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

_LOCAL_TZ = datetime.now().astimezone().tzinfo or timezone(timedelta(hours=8))
_FRAC_TRIM_RE = re.compile(r"(\.\d{6})\d+")


@contextlib.contextmanager
def open_sqlite_readonly(
    db_path: Path,
    max_wal_snapshot_mb: float = 32.0,
) -> Iterator[sqlite3.Connection]:
    """以对原目录绝对零写入的方式打开 SQLite 数据库。

    策略：
    1. 无 -wal 或 -wal 为空：直接使用 mode=ro&immutable=1 直读，绝不创建 -shm 或更改 mtime。
    2. 存在非空 -wal 且总大小 <= max_wal_snapshot_mb：纯二进制只读复制 .db 与 .db-wal 到系统
       独立临时目录，在临时副本中读取最新未落盘数据，退出时销毁临时目录。
    3. 大型数据库存在非空 -wal：退回 mode=ro&immutable=1，不复制大文件且绝不触碰原目录。
    """
    wal_path = Path(f"{db_path}-wal")
    wal_nonempty = False
    wal_size = 0
    try:
        if wal_path.is_file():
            wal_size = wal_path.stat().st_size
            wal_nonempty = wal_size > 0
    except OSError:
        wal_nonempty = False

    if wal_nonempty:
        try:
            db_size = db_path.stat().st_size
            total_mb = (db_size + wal_size) / (1024 * 1024)
        except OSError:
            total_mb = max_wal_snapshot_mb + 1

        if total_mb <= max_wal_snapshot_mb:
            tmp_dir = tempfile.TemporaryDirectory(prefix="agent_sess_ro_")
            conn: sqlite3.Connection | None = None
            try:
                tmp_root = Path(tmp_dir.name)
                tmp_db = tmp_root / db_path.name
                tmp_wal = tmp_root / wal_path.name
                # 纯二进制只读流复制，不调用元数据修改，不锁原文件
                with open(db_path, "rb") as src, open(tmp_db, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                with open(wal_path, "rb") as src, open(tmp_wal, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                conn = sqlite3.connect(str(tmp_db), timeout=5.0)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA query_only = ON")
                yield conn
            finally:
                if conn is not None:
                    with contextlib.suppress(Exception):
                        conn.close()
                with contextlib.suppress(Exception):
                    tmp_dir.cleanup()
            return

    # 默认：immutable=1 零写入直读
    uri = f"file:{db_path.as_posix()}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        with contextlib.suppress(Exception):
            conn.close()


def sqlite_table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    """安全获取表列名集合，表不存在时返回空集合。"""
    try:
        rows = conn.execute(f'PRAGMA table_info("{table_name}")').fetchall()
        return {str(r[1]) for r in rows}
    except sqlite3.Error:
        return set()


def read_first_line(path: Path, max_bytes: int = 4 * 1024 * 1024) -> str:
    """分块读取文件首行，避免整读大文件。"""
    chunks: list[bytes] = []
    total = 0
    try:
        with open(path, "rb") as f:
            while total < max_bytes:
                buf = f.read(65536)
                if not buf:
                    break
                nl = buf.find(b"\n")
                if nl >= 0:
                    chunks.append(buf[:nl])
                    break
                chunks.append(buf)
                total += len(buf)
    except OSError:
        return ""
    return b"".join(chunks).decode("utf-8", errors="replace").rstrip("\r")


def iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """流式只读解析 JSONL 文件，自动跳过损坏行或非对象行。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except Exception:
                    continue
                if isinstance(obj, dict):
                    yield obj
    except OSError:
        return


def parse_timestamp(value: Any) -> float:
    """将秒/毫秒/微秒/纳秒数值或 ISO 字符串统一解析为 UTC epoch 秒。"""
    if value is None or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        v = float(value)
        if v <= 0:
            return 0.0
        if v > 1e17:  # 纳秒
            return v / 1e9
        if v > 1e14:  # 微秒
            return v / 1e6
        if v > 1e11:  # 毫秒
            return v / 1e3
        return v
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return 0.0
        # 纯数字字符串
        try:
            return parse_timestamp(float(s))
        except ValueError:
            pass
        try:
            iso = s.replace("Z", "+00:00")
            iso = _FRAC_TRIM_RE.sub(r"\1", iso)
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            return 0.0
    return 0.0


def format_local_time(ts: float | Any) -> str:
    """把时间戳格式化为本地易读时间 YYYY-MM-DD HH:MM:SS。"""
    sec = ts if isinstance(ts, float) else parse_timestamp(ts)
    if sec <= 0:
        return ""
    try:
        dt = datetime.fromtimestamp(sec, tz=timezone.utc).astimezone(_LOCAL_TZ)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def make_preview(text: str | None, limit: int = 120) -> str:
    """将多行文本压缩为单行摘要。"""
    if not text:
        return ""
    s = re.sub(r"\s+", " ", text).strip()
    if len(s) <= limit:
        return s
    return s[: limit - 1] + "…"
