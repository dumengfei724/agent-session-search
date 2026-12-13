#!/usr/bin/env python3
"""跨平台安装/卸载脚本：部署共享 Skill 并向三家客户端注册只读 MCP Server。

用法示例：
  python install.py                         # 安装共享 Skill + 注册 Claude Code / Codex / Antigravity MCP
  python install.py --skill-only            # 仅安装共享 Skill，不改任何客户端 MCP 配置
  python install.py --agents claude,codex   # 仅针对指定客户端安装
  python install.py --dry-run               # 预演变更，不写入磁盘
  python install.py --uninstall             # 卸载 MCP 注册与 Skill 软链（保留备份）
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from datetime import datetime
from pathlib import Path

SKILL_NAME = "agent-session-search"
ALL_AGENTS = ("claude", "codex", "antigravity")


def _configure_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _backup_file(path: Path, ts: str, dry_run: bool) -> Path | None:
    if not path.exists():
        return None
    bak = path.with_name(f"{path.name}.bak-{ts}")
    if not dry_run:
        shutil.copy2(path, bak)
    return bak


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    if hasattr(os.path, "isjunction") and os.path.isjunction(path):
        return True
    return False


def _create_dir_link(link_path: Path, target: Path, dry_run: bool) -> str:
    if link_path.exists() or _is_link_or_junction(link_path):
        try:
            if link_path.resolve() == target.resolve():
                return f"已存在且指向一致：{link_path}"
        except OSError:
            pass
        return f"跳过（目标已存在且非本仓库）：{link_path}"

    if dry_run:
        return f"[dry-run] 将创建目录联接/软链：{link_path} -> {target}"

    link_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target)],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        os.symlink(target, link_path, target_is_directory=True)
    return f"已创建目录联接/软链：{link_path} -> {target}"


def _remove_dir_link(link_path: Path, target: Path, dry_run: bool) -> str:
    if not (link_path.exists() or _is_link_or_junction(link_path)):
        return f"无需清理（不存在）：{link_path}"
    if not _is_link_or_junction(link_path):
        return f"跳过（非软链/联接，避免误删实体目录）：{link_path}"
    try:
        if link_path.resolve() != target.resolve():
            return f"跳过（指向其他目录）：{link_path}"
    except OSError:
        pass
    if dry_run:
        return f"[dry-run] 将移除软链/联接：{link_path}"
    if os.name == "nt":
        os.rmdir(link_path)
    else:
        link_path.unlink()
    return f"已移除软链/联接：{link_path}"


def _install_json_mcp(
    cfg_path: Path,
    py_exe: str,
    mcp_script: str,
    include_type_stdio: bool,
    ts: str,
    dry_run: bool,
) -> str:
    bak = _backup_file(cfg_path, ts, dry_run)
    raw = cfg_path.read_text(encoding="utf-8").strip() if cfg_path.exists() else ""
    data = json.loads(raw) if raw else {}
    servers = data.setdefault("mcpServers", {})

    entry: dict[str, object] = {}
    if include_type_stdio:
        entry["type"] = "stdio"
    entry["command"] = py_exe
    entry["args"] = ["-X", "utf8", mcp_script]
    entry["env"] = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    servers[SKILL_NAME] = entry

    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    json.loads(rendered)
    if dry_run:
        return f"[dry-run] 将写入 {cfg_path}"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(rendered, encoding="utf-8")
    json.loads(cfg_path.read_text(encoding="utf-8"))
    bak_msg = f"（备份：{bak.name}）" if bak else ""
    return f"已注册 MCP：{cfg_path}{bak_msg}"


def _uninstall_json_mcp(cfg_path: Path, ts: str, dry_run: bool) -> str:
    if not cfg_path.exists():
        return f"无需清理（文件不存在）：{cfg_path}"
    raw = cfg_path.read_text(encoding="utf-8").strip()
    if not raw:
        return f"无需清理（空文件）：{cfg_path}"
    data = json.loads(raw)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or SKILL_NAME not in servers:
        return f"无需清理（未注册）：{cfg_path}"
    if dry_run:
        return f"[dry-run] 将从 {cfg_path} 移除 {SKILL_NAME}"
    bak = _backup_file(cfg_path, ts, dry_run=False)
    del servers[SKILL_NAME]
    cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    bak_msg = f"（备份：{bak.name}）" if bak else ""
    return f"已移除 MCP 注册：{cfg_path}{bak_msg}"


def _toml_literal(val: str) -> str:
    # 单引号字面量避免 Windows 反斜杠转义问题；若含单引号则退回双引号转义
    if "'" not in val:
        return f"'{val}'"
    escaped = val.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _strip_codex_toml_section(raw_toml: str) -> str:
    """仅删除 [mcp_servers.agent-session-search] 及其子段 [mcp_servers.agent-session-search.*]。"""
    lines = raw_toml.splitlines(keepends=True)
    out: list[str] = []
    skipping = False
    header_re = re.compile(r"^\s*\[([^\]]+)\]\s*$")
    target_prefix = f"mcp_servers.{SKILL_NAME}"
    for ln in lines:
        m = header_re.match(ln)
        if m:
            sec = m.group(1).strip()
            skipping = sec == target_prefix or sec.startswith(target_prefix + ".")
        if not skipping:
            out.append(ln)
    return "".join(out)


def _install_codex_mcp(
    cfg_path: Path,
    py_exe: str,
    mcp_script: str,
    ts: str,
    dry_run: bool,
) -> str:
    bak = _backup_file(cfg_path, ts, dry_run)
    raw = cfg_path.read_text(encoding="utf-8") if cfg_path.exists() else ""
    if raw.strip():
        tomllib.loads(raw)
    cleaned = _strip_codex_toml_section(raw).rstrip()
    block = (
        f"[mcp_servers.{SKILL_NAME}]\n"
        f"command = {_toml_literal(py_exe)}\n"
        f'args = ["-X", "utf8", {_toml_literal(mcp_script)}]\n'
        "startup_timeout_sec = 15.0\n\n"
        f"[mcp_servers.{SKILL_NAME}.env]\n"
        'PYTHONUTF8 = "1"\n'
        'PYTHONIOENCODING = "utf-8"\n'
    )
    new_toml = (cleaned + "\n\n" + block) if cleaned else block
    tomllib.loads(new_toml)
    if dry_run:
        return f"[dry-run] 将写入 {cfg_path}"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(new_toml, encoding="utf-8")
    tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    bak_msg = f"（备份：{bak.name}）" if bak else ""
    return f"已注册 MCP：{cfg_path}{bak_msg}"


def _uninstall_codex_mcp(cfg_path: Path, ts: str, dry_run: bool) -> str:
    if not cfg_path.exists():
        return f"无需清理（文件不存在）：{cfg_path}"
    raw = cfg_path.read_text(encoding="utf-8")
    parsed = tomllib.loads(raw) if raw.strip() else {}
    if SKILL_NAME not in (parsed.get("mcp_servers") or {}):
        return f"无需清理（未注册）：{cfg_path}"
    new_toml = _strip_codex_toml_section(raw).rstrip() + "\n"
    tomllib.loads(new_toml)
    if dry_run:
        return f"[dry-run] 将从 {cfg_path} 移除 {SKILL_NAME}"
    bak = _backup_file(cfg_path, ts, dry_run=False)
    cfg_path.write_text(new_toml, encoding="utf-8")
    bak_msg = f"（备份：{bak.name}）" if bak else ""
    return f"已移除 MCP 注册：{cfg_path}{bak_msg}"


def run_install(
    repo_root: Path,
    home: Path,
    agents: list[str],
    install_skill: bool,
    install_mcp: bool,
    python_exe: str,
    uninstall: bool = False,
    dry_run: bool = False,
) -> list[str]:
    logs: list[str] = []
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    mcp_script = str((repo_root / "scripts" / "mcp_server.py").resolve())

    if not Path(mcp_script).is_file():
        raise FileNotFoundError(f"找不到 MCP 脚本：{mcp_script}")

    # 1. Skill 软链 / 目录联接
    if install_skill:
        link_targets: list[Path] = []
        # Antigravity 原生自动发现 ~/.agents/skills/<name>
        if "antigravity" in agents:
            link_targets.append(home / ".agents" / "skills" / SKILL_NAME)
        if "claude" in agents:
            link_targets.append(home / ".claude" / "skills" / SKILL_NAME)
        if "codex" in agents:
            link_targets.append(home / ".codex" / "skills" / SKILL_NAME)

        for link_path in link_targets:
            if uninstall:
                logs.append(_remove_dir_link(link_path, repo_root, dry_run))
            else:
                logs.append(_create_dir_link(link_path, repo_root, dry_run))

    # 2. MCP 客户端配置
    if install_mcp:
        if "claude" in agents:
            cc_cfg = home / ".claude.json"
            if uninstall:
                logs.append(_uninstall_json_mcp(cc_cfg, ts, dry_run))
            else:
                logs.append(_install_json_mcp(cc_cfg, python_exe, mcp_script, True, ts, dry_run))
        if "codex" in agents:
            cx_cfg = home / ".codex" / "config.toml"
            if uninstall:
                logs.append(_uninstall_codex_mcp(cx_cfg, ts, dry_run))
            else:
                logs.append(_install_codex_mcp(cx_cfg, python_exe, mcp_script, ts, dry_run))
        if "antigravity" in agents:
            ag_cfg = home / ".gemini" / "config" / "mcp_config.json"
            if uninstall:
                logs.append(_uninstall_json_mcp(ag_cfg, ts, dry_run))
            else:
                logs.append(_install_json_mcp(ag_cfg, python_exe, mcp_script, False, ts, dry_run))

    return logs


def main(argv: list[str] | None = None) -> int:
    _configure_utf8()
    ap = argparse.ArgumentParser(description="安装或卸载 agent-session-search（共享 Skill + 只读 MCP Server）")
    ap.add_argument(
        "--agents",
        default="claude,codex,antigravity",
        help="目标客户端（逗号分隔，默认 claude,codex,antigravity）",
    )
    ap.add_argument("--skill-only", action="store_true", help="仅安装/卸载 Skill 软链，不修改 MCP 配置")
    ap.add_argument("--mcp-only", action="store_true", help="仅注册/卸载 MCP 配置，不处理 Skill 软链")
    ap.add_argument("--python", default=sys.executable, help="指定运行 mcp_server.py 的 Python 解释器路径")
    ap.add_argument("--home", default=None, help="自定义用户主目录（默认当前用户 HOME，主要用于测试）")
    ap.add_argument("--uninstall", action="store_true", help="卸载 MCP 注册与 Skill 软链")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划操作，不实际修改磁盘")
    args = ap.parse_args(argv)

    agents = [a.strip().lower() for a in args.agents.split(",") if a.strip()]
    invalid = [a for a in agents if a not in ALL_AGENTS]
    if invalid:
        print(f"不支持的客户端：{', '.join(invalid)}（可选：{', '.join(ALL_AGENTS)}）", file=sys.stderr)
        return 2

    install_skill = not args.mcp_only
    install_mcp = not args.skill_only
    repo_root = Path(__file__).resolve().parent
    home = Path(args.home).resolve() if args.home else Path.home()

    logs = run_install(
        repo_root=repo_root,
        home=home,
        agents=agents,
        install_skill=install_skill,
        install_mcp=install_mcp,
        python_exe=args.python,
        uninstall=args.uninstall,
        dry_run=args.dry_run,
    )
    for line in logs:
        print(line)
    if not args.dry_run and not args.uninstall and install_mcp:
        print("\n完成。请重启或重载对应客户端使只读 MCP 工具生效。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
