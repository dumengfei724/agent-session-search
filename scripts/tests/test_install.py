"""install.py 隔离目录安装、幂等重装与卸载测试（绝不触碰真实用户目录）。"""

from __future__ import annotations

import json
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import install as installer  # noqa: E402


class TestInstaller(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_installer_home_")
        self.fake_home = Path(self._tmp.name)
        # 预置既有配置，确认安装不会破坏其他字段
        (self.fake_home / ".claude.json").write_text(
            json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "echo"}}}),
            encoding="utf-8",
        )
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "config.toml").write_text(
            'model = "demo"\n\n[mcp_servers.other]\ncommand = "echo"\n',
            encoding="utf-8",
        )
        ag_cfg_dir = self.fake_home / ".gemini" / "config"
        ag_cfg_dir.mkdir(parents=True)
        (ag_cfg_dir / "mcp_config.json").write_text("", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_dry_run_makes_no_changes(self) -> None:
        before_cc = (self.fake_home / ".claude.json").read_text(encoding="utf-8")
        before_cx = (self.fake_home / ".codex" / "config.toml").read_text(encoding="utf-8")
        installer.run_install(
            repo_root=_REPO_ROOT,
            home=self.fake_home,
            agents=["claude", "codex", "antigravity"],
            install_skill=True,
            install_mcp=True,
            python_exe=sys.executable,
            dry_run=True,
        )
        self.assertEqual((self.fake_home / ".claude.json").read_text(encoding="utf-8"), before_cc)
        self.assertEqual((self.fake_home / ".codex" / "config.toml").read_text(encoding="utf-8"), before_cx)
        self.assertFalse((self.fake_home / ".claude" / "skills" / installer.SKILL_NAME).exists())

    def test_install_idempotent_and_uninstall(self) -> None:
        # 1. 首次安装
        installer.run_install(
            repo_root=_REPO_ROOT,
            home=self.fake_home,
            agents=["claude", "codex", "antigravity"],
            install_skill=True,
            install_mcp=True,
            python_exe=sys.executable,
        )
        cc_data = json.loads((self.fake_home / ".claude.json").read_text(encoding="utf-8"))
        self.assertEqual(cc_data["theme"], "dark")
        self.assertIn("other", cc_data["mcpServers"])
        self.assertIn(installer.SKILL_NAME, cc_data["mcpServers"])

        cx_data = tomllib.loads((self.fake_home / ".codex" / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(cx_data["model"], "demo")
        self.assertIn("other", cx_data["mcp_servers"])
        self.assertIn(installer.SKILL_NAME, cx_data["mcp_servers"])

        ag_data = json.loads((self.fake_home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn(installer.SKILL_NAME, ag_data["mcpServers"])

        for rel in (
            Path(".agents/skills") / installer.SKILL_NAME / "SKILL.md",
            Path(".claude/skills") / installer.SKILL_NAME / "SKILL.md",
            Path(".codex/skills") / installer.SKILL_NAME / "SKILL.md",
        ):
            self.assertTrue((self.fake_home / rel).is_file())

        # 2. 幂等重装（不得生成重复 TOML 段）
        installer.run_install(
            repo_root=_REPO_ROOT,
            home=self.fake_home,
            agents=["claude", "codex", "antigravity"],
            install_skill=True,
            install_mcp=True,
            python_exe=sys.executable,
        )
        cx_data2 = tomllib.loads((self.fake_home / ".codex" / "config.toml").read_text(encoding="utf-8"))
        self.assertIn(installer.SKILL_NAME, cx_data2["mcp_servers"])

        # 3. 卸载（恢复干净状态且保留原有其他配置）
        installer.run_install(
            repo_root=_REPO_ROOT,
            home=self.fake_home,
            agents=["claude", "codex", "antigravity"],
            install_skill=True,
            install_mcp=True,
            python_exe=sys.executable,
            uninstall=True,
        )
        cc_after = json.loads((self.fake_home / ".claude.json").read_text(encoding="utf-8"))
        self.assertNotIn(installer.SKILL_NAME, cc_after["mcpServers"])
        self.assertIn("other", cc_after["mcpServers"])

        cx_after = tomllib.loads((self.fake_home / ".codex" / "config.toml").read_text(encoding="utf-8"))
        self.assertNotIn(installer.SKILL_NAME, cx_after["mcp_servers"])
        self.assertIn("other", cx_after["mcp_servers"])

        ag_after = json.loads((self.fake_home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertNotIn(installer.SKILL_NAME, ag_after["mcpServers"])

        self.assertFalse((self.fake_home / ".claude" / "skills" / installer.SKILL_NAME).exists())
        self.assertFalse((self.fake_home / ".codex" / "skills" / installer.SKILL_NAME).exists())


if __name__ == "__main__":
    unittest.main()
