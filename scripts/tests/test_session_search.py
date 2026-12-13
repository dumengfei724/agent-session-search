"""agent-session-search 完整单元测试、零写入不变量测试与 MCP Stdio 端到端测试。"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from mcp_server import StdioMCPServer  # noqa: E402
from session_search import SessionSearchEngine  # noqa: E402
from session_search.paths import clean_display_path, match_project, normalize_path_key  # noqa: E402

# 全部采用纯虚构示例路径与 UUID
_DEMO_PROJECT = r"E:\Projects\示例项目"
_DEMO_PROJECT_URI = "file:///e%3A/Projects/%E7%A4%BA%E4%BE%8B%E9%A1%B9%E7%9B%AE"
_CODEX_LIVE_ID = "11111111-aaaa-4000-8000-000000000001"
_CODEX_SUB_ID = "11111111-aaaa-4000-8000-000000000099"
_CODEX_HIST_ID = "22222222-bbbb-4000-8000-000000000002"
_AG_MAIN_ID = "33333333-cccc-4000-8000-000000000003"
_AG_WAL_ID = "44444444-dddd-4000-8000-000000000004"
_AG_UNASSIGNED_ID = "55555555-eeee-4000-8000-000000000005"


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int]]:
    """记录目录下所有文件的 (size, mtime_ns) 快照，用于严格零写入断言。"""
    snap: dict[str, tuple[int, int]] = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            p = Path(dirpath) / fn
            st = p.stat()
            snap[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns)
    return snap


class TestPathNormalization(unittest.TestCase):
    def test_windows_extended_and_file_uri(self) -> None:
        p1 = r"\\?\E:\Projects\示例项目"
        p2 = _DEMO_PROJECT_URI + "/"
        p3 = r"e:/Projects/示例项目"

        self.assertEqual(clean_display_path(p1), _DEMO_PROJECT)
        self.assertEqual(clean_display_path(p2), _DEMO_PROJECT)
        self.assertEqual(normalize_path_key(p1), normalize_path_key(p2))
        self.assertEqual(normalize_path_key(p1), normalize_path_key(p3))

    def test_subtree_boundary_and_bare_name(self) -> None:
        k_base = normalize_path_key(r"E:\Projects\alpha_service")
        k_v2 = normalize_path_key(r"E:\Projects\alpha_service_v2")
        k_sub = normalize_path_key(r"E:\Projects\alpha_service\docs\spec")

        self.assertTrue(match_project([k_base], r"E:\Projects\alpha_service", "subtree"))
        self.assertTrue(match_project([k_sub], r"E:\Projects\alpha_service", "subtree"))
        # 防止前缀误匹配 alpha_service_v2
        self.assertFalse(match_project([k_v2], r"E:\Projects\alpha_service", "subtree"))
        self.assertFalse(match_project([k_sub], r"E:\Projects\alpha_service", "exact"))
        # 裸中文项目名模糊匹配
        self.assertTrue(
            match_project(
                [normalize_path_key(_DEMO_PROJECT)],
                "示例项目",
                "subtree",
            )
        )


class TestUnifiedEngineAndZeroWrite(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_agent_sess_")
        self.root = Path(self._tmp.name)
        self.claude_dir = self.root / ".claude"
        self.codex_dir = self.root / ".codex"
        self.gemini_dir = self.root / ".gemini"
        self._ag_writer_conn: sqlite3.Connection | None = None
        self._build_claude_fixtures()
        self._build_codex_fixtures()
        self._build_antigravity_fixtures()
        self.engine = SessionSearchEngine(
            claude_dir=self.claude_dir,
            codex_dir=self.codex_dir,
            gemini_dir=self.gemini_dir,
        )

    def tearDown(self) -> None:
        if self._ag_writer_conn is not None:
            self._ag_writer_conn.close()
            self._ag_writer_conn = None
        self._tmp.cleanup()

    def _build_claude_fixtures(self) -> None:
        proj_dir = self.claude_dir / "projects" / "E--Projects-----"
        proj_dir.mkdir(parents=True)
        main_file = proj_dir / "cc-main-1111.jsonl"
        lines = [
            {
                "type": "user",
                "cwd": _DEMO_PROJECT,
                "isMeta": True,
                "timestamp": "2026-01-10T01:00:00Z",
                "message": {"role": "user", "content": "SYSTEM INJECTED META"},
            },
            {
                "type": "user",
                "cwd": _DEMO_PROJECT,
                "isMeta": False,
                "timestamp": "2026-01-10T01:01:00Z",
                "message": {"role": "user", "content": "请核对 2024 年缓存失效策略与一致性问题"},
            },
            {
                "type": "assistant",
                "cwd": _DEMO_PROJECT,
                "timestamp": "2026-01-10T01:02:00Z",
                "message": {
                    "role": "assistant",
                    "model": "claude-demo",
                    "content": [
                        {"type": "thinking", "thinking": "先检查缓存配置模块"},
                        {"type": "tool_use", "name": "Read", "input": {"file": "cache_config.py"}},
                        {"type": "text", "text": "已核对：2024 版缓存失效策略需补充版本号校验以保证一致性。"},
                    ],
                },
            },
            {"type": "ai-title", "aiTitle": "2024缓存失效策略核对", "sessionId": "cc-main-1111"},
        ]
        main_file.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")

        # 子 Agent 会话
        sub_dir = proj_dir / "cc-main-1111" / "subagents"
        sub_dir.mkdir(parents=True)
        sub_file = sub_dir / "agent-sub-1.jsonl"
        sub_lines = [
            {
                "type": "user",
                "cwd": _DEMO_PROJECT,
                "timestamp": "2026-01-10T01:03:00Z",
                "message": {"role": "user", "content": "子代理检查任务"},
            },
            {
                "type": "assistant",
                "cwd": _DEMO_PROJECT,
                "timestamp": "2026-01-10T01:04:00Z",
                "message": {"role": "assistant", "content": [{"type": "text", "text": "子代理完成"}]},
            },
        ]
        sub_file.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in sub_lines), encoding="utf-8")

    def _build_codex_fixtures(self) -> None:
        self.codex_dir.mkdir(parents=True)
        rollout_dir = self.codex_dir / "sessions" / "2026" / "01" / "10"
        rollout_dir.mkdir(parents=True)
        live_rollout = rollout_dir / f"rollout-2026-01-10T15-00-00-{_CODEX_LIVE_ID}.jsonl"
        live_lines = [
            {
                "type": "session_meta",
                "timestamp": "2026-01-10T07:00:00Z",
                "payload": {
                    "id": _CODEX_LIVE_ID,
                    "cwd": _DEMO_PROJECT,
                    "thread_source": "user",
                },
            },
            {
                "type": "response_item",
                "timestamp": "2026-01-10T07:00:01Z",
                "payload": {
                    "type": "message",
                    "id": "msg_inject",
                    "role": "user",
                    "content": [{"type": "input_text", "text": f"# AGENTS.md instructions for {_DEMO_PROJECT}\n<INSTRUCTIONS>内部规则"}],
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-01-10T07:00:02Z",
                "payload": {
                    "type": "item_completed",
                    "item": {
                        "type": "UserMessage",
                        "id": "u1",
                        "content": [{"type": "Text", "text": "请复核 2024 索引分片的超时阈值"}],
                    },
                },
            },
            {
                "type": "response_item",
                "timestamp": "2026-01-10T07:00:05Z",
                "payload": {
                    "type": "message",
                    "id": "a1",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "复核结论：调高重试退避后超时率显著下降。"}],
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-01-10T07:00:06Z",
                "payload": {
                    "type": "task_complete",
                    "last_agent_message": "复核结论：调高重试退避后超时率显著下降。",
                },
            },
        ]
        live_rollout.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in live_lines), encoding="utf-8")

        (self.codex_dir / "session_index.jsonl").write_text(
            json.dumps(
                {
                    "id": _CODEX_LIVE_ID,
                    "thread_name": "索引分片超时阈值复核",
                    "updated_at": "2026-01-10T07:01:00Z",
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

        st_conn = sqlite3.connect(str(self.codex_dir / "state_5.sqlite"))
        st_conn.execute("PRAGMA journal_mode=WAL")
        st_conn.execute(
            """
            CREATE TABLE threads (
                id TEXT PRIMARY KEY,
                rollout_path TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                source TEXT NOT NULL,
                cwd TEXT NOT NULL,
                title TEXT NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0,
                first_user_message TEXT NOT NULL DEFAULT '',
                thread_source TEXT,
                name TEXT,
                preview TEXT NOT NULL DEFAULT ''
            )
            """
        )
        st_conn.execute(
            """
            CREATE TABLE thread_spawn_edges (
                parent_thread_id TEXT NOT NULL,
                child_thread_id TEXT NOT NULL PRIMARY KEY,
                status TEXT NOT NULL
            )
            """
        )
        st_conn.execute(
            "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _CODEX_LIVE_ID,
                f"\\\\?\\{live_rollout}",
                1768028400,
                1768028500,
                "vscode",
                f"\\\\?\\{_DEMO_PROJECT}",
                "原标题",
                0,
                "请复核 2024 索引分片的超时阈值",
                "user",
                None,
                "",
            ),
        )
        # 仅存在于 thread_history_1.sqlite 的已归档历史线程（rollout 文件已清理）
        st_conn.execute(
            "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _CODEX_HIST_ID,
                r"C:\nonexistent\rollout-old.jsonl",
                1760000000,
                1760001000,
                "vscode",
                f"\\\\?\\{_DEMO_PROJECT}",
                "早期架构讨论",
                1,
                "早期方案里数据库连接池怎么拆分？",
                "user",
                "早期连接池架构讨论",
                "",
            ),
        )
        # 子 Agent 线程
        st_conn.execute(
            "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _CODEX_SUB_ID,
                r"C:\nonexistent\rollout-sub.jsonl",
                1768028450,
                1768028460,
                json.dumps({"subagent": {"thread_spawn": {"parent_thread_id": _CODEX_LIVE_ID}}}),
                f"\\\\?\\{_DEMO_PROJECT}",
                "子线程任务",
                0,
                "子线程检查",
                "subagent",
                None,
                "",
            ),
        )
        st_conn.execute(
            "INSERT INTO thread_spawn_edges VALUES (?, ?, ?)",
            (_CODEX_LIVE_ID, _CODEX_SUB_ID, "completed"),
        )
        st_conn.commit()
        st_conn.close()

        th_conn = sqlite3.connect(str(self.codex_dir / "thread_history_1.sqlite"))
        th_conn.execute("PRAGMA journal_mode=WAL")
        th_conn.execute(
            """
            CREATE TABLE thread_items (
                thread_id TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                rollout_ordinal INTEGER NOT NULL,
                created_at_ms INTEGER NOT NULL,
                item_json TEXT NOT NULL,
                item_type TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (thread_id, turn_id, item_id)
            )
            """
        )
        long_reply = "长文段首：" + ("连接池隔离与健康检查细节。" * 30) + "长文段尾标记XYZ"
        items = [
            (
                _CODEX_HIST_ID,
                "t1",
                "i1",
                1,
                1760000100000,
                json.dumps(
                    {
                        "type": "userMessage",
                        "content": [{"type": "text", "text": "早期方案里数据库连接池怎么拆分？"}],
                    },
                    ensure_ascii=False,
                ),
                "userMessage",
            ),
            (
                _CODEX_HIST_ID,
                "t1",
                "i2",
                2,
                1760000200000,
                json.dumps({"type": "agentMessage", "text": long_reply}, ensure_ascii=False),
                "agentMessage",
            ),
            (
                _CODEX_HIST_ID,
                "t1",
                "i3",
                3,
                1760000300000,
                json.dumps({"type": "commandExecution", "command": "pytest -q", "output": "OK"}, ensure_ascii=False),
                "commandExecution",
            ),
            (
                _CODEX_HIST_ID,
                "t2",
                "i4",
                4,
                1760000400000,
                json.dumps({"type": "userMessage", "content": [{"type": "text", "text": "那限流与熔断怎么配合？"}]}, ensure_ascii=False),
                "userMessage",
            ),
            (
                _CODEX_HIST_ID,
                "t2",
                "i5",
                5,
                1760000500000,
                json.dumps({"type": "agentMessage", "text": "可以通过令牌桶限流与半开熔断两条路径协同。"}, ensure_ascii=False),
                "agentMessage",
            ),
        ]
        th_conn.executemany("INSERT INTO thread_items VALUES (?, ?, ?, ?, ?, ?, ?)", items)
        th_conn.commit()
        th_conn.close()

    def _build_antigravity_fixtures(self) -> None:
        ag = self.gemini_dir / "antigravity"
        ag.mkdir(parents=True)
        proj_cfg = self.gemini_dir / "config" / "projects"
        proj_cfg.mkdir(parents=True)
        (proj_cfg / "proj-demo.json").write_text(
            json.dumps(
                {
                    "id": "proj-demo",
                    "name": "示例项目",
                    "projectResources": {
                        "resources": [{"folderUri": _DEMO_PROJECT_URI}]
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        # conversation_summaries.db：保留活跃未 checkpoint 的 -wal 文件
        db_path = ag / "conversation_summaries.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute(
            """
            CREATE TABLE conversation_summaries (
                conversation_id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT "",
                preview TEXT NOT NULL DEFAULT "",
                step_count INTEGER NOT NULL DEFAULT 0,
                last_modified_time DATETIME NOT NULL,
                workspace_uris TEXT NOT NULL,
                project_id TEXT NOT NULL DEFAULT "",
                parent_conversation_id TEXT NOT NULL DEFAULT "",
                nesting_depth INTEGER NOT NULL DEFAULT 0,
                last_user_input_time DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _AG_MAIN_ID,
                "缓存策略与一致性疑问",
                "缓存策略与一致性疑问",
                4,
                "2026-01-10 13:07:09+00:00",
                json.dumps([_DEMO_PROJECT_URI]),
                "proj-demo",
                "",
                0,
                "2026-01-10 06:53:01+00:00",
            ),
        )
        conn.commit()
        # 写入第二条记录到 WAL 且不 checkpoint
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _AG_WAL_ID,
                "WAL中最新未落盘对话",
                "WAL最新会话",
                2,
                "2026-01-10 14:00:00+00:00",
                "",
                "proj-demo",
                "",
                0,
                "2026-01-10 13:59:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _AG_UNASSIGNED_ID,
                "未绑定项目会话",
                "全局问题",
                2,
                "2026-01-09 10:00:00+00:00",
                "",
                "outside-of-project",
                "",
                0,
                "2026-01-09 09:59:00+00:00",
            ),
        )
        conn.commit()
        self._ag_writer_conn = conn

        ann_dir = ag / "annotations"
        ann_dir.mkdir(parents=True)
        (ann_dir / f"{_AG_MAIN_ID}.pbtxt").write_text(
            'title:"缓存一致性标注标题"  last_user_view_time:{seconds:1768050000}',
            encoding="utf-8",
        )

        logs = ag / "brain" / _AG_MAIN_ID / ".system_generated" / "logs"
        logs.mkdir(parents=True)
        ag_lines = [
            {
                "step_index": 0,
                "type": "USER_INPUT",
                "created_at": "2026-01-10T06:53:01Z",
                "content": "<USER_REQUEST>\n为什么之前 2024 版缓存没有开启双写一致性？\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nLOCAL TIME NOISE\n</ADDITIONAL_METADATA>",
            },
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-01-10T06:53:05Z",
                "model": "gemini-demo",
                "thinking": "先看部署配置差异",
                "content": "主要原因是 2024 版在多节点同步上存在时钟偏移，需要统一失效策略。",
                "tool_calls": "[{'name': 'read_file'}]",
            },
            {
                "step_index": 2,
                "type": "GENERIC",
                "created_at": "2026-01-10T06:53:06Z",
                "content": "TOOL OUTPUT OK",
            },
        ]
        (logs / "transcript_full.jsonl").write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in ag_lines),
            encoding="utf-8",
        )

    def test_cross_agent_list_and_wal_live_read(self) -> None:
        res = self.engine.list_sessions(project=_DEMO_PROJECT)
        self.assertEqual(res["total"], 5)
        self.assertEqual(res["by_agent"], {"claude": 1, "codex": 2, "antigravity": 2})
        self.assertEqual(res.get("unassigned_skipped"), 1)

        refs = {s["ref"] for s in res["sessions"]}
        self.assertIn(f"antigravity:{_AG_WAL_ID}", refs)
        ag_main = next(s for s in res["sessions"] if s["session_id"] == _AG_MAIN_ID)
        self.assertEqual(ag_main["title"], "缓存一致性标注标题")
        cx_live = next(s for s in res["sessions"] if s["session_id"] == _CODEX_LIVE_ID)
        self.assertEqual(cx_live["title"], "索引分片超时阈值复核")

        res_sub = self.engine.list_sessions(project=_DEMO_PROJECT, include_subagents=True)
        self.assertEqual(res_sub["total"], 7)

    def test_chinese_search_across_all_three_agents(self) -> None:
        res = self.engine.search_sessions(query="2024 一致性", project=_DEMO_PROJECT)
        agents_hit = {h["session"]["agent"] for h in res["hits"]}
        self.assertEqual(agents_hit, {"claude", "antigravity"})

        res_cx = self.engine.search_sessions(query="限流 熔断", project=_DEMO_PROJECT, agents=["codex"])
        self.assertEqual(res_cx["total_hits"], 1)
        hit = res_cx["hits"][0]
        self.assertEqual(hit["session"]["session_id"], _CODEX_HIST_ID)
        snip_idx = hit["snippets"][0]["message_index"]
        page = self.engine.read_session(ref=hit["session"]["ref"], offset=snip_idx, limit=1)
        self.assertEqual(page["messages"][0]["index"], snip_idx)

    def test_read_cleaning_dedup_and_lossless_pagination(self) -> None:
        # 共享前缀应触发歧义保护，完整 ref 精准定位
        with self.assertRaises(ValueError):
            self.engine.read_session(ref="codex:11111111")
        cx_live = self.engine.read_session(ref=f"codex:{_CODEX_LIVE_ID}")
        self.assertEqual(cx_live["total_messages"], 2)
        self.assertEqual(cx_live["messages"][0]["role"], "user")
        self.assertEqual(cx_live["messages"][0]["text"], "请复核 2024 索引分片的超时阈值")
        self.assertEqual(cx_live["messages"][1]["role"], "assistant")

        # Antigravity：剥离 <USER_REQUEST> 与 <ADDITIONAL_METADATA>
        ag_read = self.engine.read_session(ref="antigravity:33333333")
        self.assertEqual(ag_read["total_messages"], 2)
        self.assertEqual(ag_read["messages"][0]["text"], "为什么之前 2024 版缓存没有开启双写一致性？")
        self.assertNotIn("LOCAL TIME NOISE", ag_read["messages"][0]["text"])

        ag_full = self.engine.read_session(
            ref="antigravity:33333333",
            include_tools=True,
            include_thinking=True,
        )
        roles = [m["role"] for m in ag_full["messages"]]
        self.assertIn("thinking", roles)
        self.assertIn("tool", roles)

        # Codex 历史 SQLite 超长单条消息无损续读 + from_end
        p1 = self.engine.read_session(
            ref="codex:22222222",
            offset=0,
            limit=2,
            max_chars=200,
            max_message_chars=120,
        )
        self.assertEqual(p1["returned_count"], 2)
        self.assertTrue(p1["has_more"])
        self.assertEqual(p1["next_offset"], 2)
        self.assertIn("truncated_messages", p1)
        trunc = p1["truncated_messages"][0]
        self.assertEqual(trunc["index"], 1)

        assembled = p1["messages"][1]["text"]
        c_off = trunc["next_char_offset"]
        while c_off is not None:
            nxt = self.engine.read_session(
                ref="codex:22222222",
                offset=1,
                limit=1,
                max_chars=0,
                max_message_chars=120,
                char_offset=c_off,
            )
            assembled += nxt["messages"][0]["text"]
            tslice = nxt["messages"][0].get("text_slice") or {}
            c_off = tslice.get("next_char_offset")
        self.assertTrue(assembled.startswith("长文段首："))
        self.assertTrue(assembled.endswith("长文段尾标记XYZ"))

        tail = self.engine.read_session(ref="codex:22222222", limit=2, from_end=True)
        self.assertEqual(tail["returned_range"], [2, 4])
        self.assertTrue(tail["has_prev"])
        self.assertEqual(tail["prev_offset"], 0)

    def test_strict_zero_write_and_offline_invariant(self) -> None:
        ag_wal = self.gemini_dir / "antigravity" / "conversation_summaries.db-wal"
        self.assertTrue(ag_wal.is_file() and ag_wal.stat().st_size > 0)

        before = _snapshot_tree(self.root)
        self.engine.list_projects()
        self.engine.list_sessions(project=_DEMO_PROJECT, include_subagents=True)
        self.engine.search_sessions(query="2024", all_projects=True, include_tools=True)
        self.engine.read_session(ref="claude:cc-main-1111", include_tools=True, include_thinking=True)
        self.engine.read_session(ref=f"codex:{_CODEX_LIVE_ID}", include_tools=True, include_thinking=True)
        self.engine.read_session(ref="codex:22222222", include_tools=True, include_thinking=True)
        self.engine.read_session(ref="antigravity:33333333", include_tools=True, include_thinking=True)
        after = _snapshot_tree(self.root)

        self.assertEqual(before, after, "只读检索过程绝不允许对原目录产生任何文件变更或 mtime 变动")

    def test_mcp_server_handler_and_subprocess_protocol(self) -> None:
        srv = StdioMCPServer(engine=self.engine)
        init = srv.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
        )
        assert init is not None
        self.assertEqual(init["result"]["serverInfo"]["name"], "agent-session-search")
        self.assertIn("instructions", init["result"])

        tlist = srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        assert tlist is not None
        tools = tlist["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["list_projects", "list_sessions", "search_sessions", "read_session"])
        for t in tools:
            self.assertTrue(t["annotations"]["readOnlyHint"])
            self.assertFalse(t["annotations"]["destructiveHint"])

        call = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "search_sessions",
                    "arguments": {"query": "一致性", "project": _DEMO_PROJECT},
                },
            }
        )
        assert call is not None
        self.assertFalse(call["result"]["isError"])
        payload = json.loads(call["result"]["content"][0]["text"])
        self.assertGreaterEqual(payload["total_hits"], 2)

        # 真实子进程 Stdio 管道通信测试
        proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", str(_SCRIPTS_DIR / "mcp_server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdin is not None and proc.stdout is not None
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "list_projects", "arguments": {}}},
        ]
        raw_in = ("\n".join(json.dumps(r, ensure_ascii=False) for r in reqs) + "\n").encode("utf-8")
        out_bytes, err_bytes = proc.communicate(raw_in, timeout=20)
        self.assertEqual(proc.returncode, 0, f"stderr={err_bytes.decode('utf-8', errors='replace')}")
        resp_lines = [json.loads(ln) for ln in out_bytes.decode("utf-8").splitlines() if ln.strip()]
        self.assertEqual([r["id"] for r in resp_lines], [1, 2, 3, 4])
        self.assertEqual(len(resp_lines[2]["result"]["tools"]), 4)
        self.assertFalse(resp_lines[3]["result"]["isError"])

    def test_no_network_modules_imported(self) -> None:
        code = (
            "import sys; "
            f"sys.path.insert(0, {str(_SCRIPTS_DIR)!r}); "
            "import session_search, cli, mcp_server; "
            "bad = [m for m in ('socket', 'http.client', 'urllib.request', 'requests', 'httpx') if m in sys.modules]; "
            "print(','.join(bad))"
        )
        out = subprocess.check_output([sys.executable, "-X", "utf8", "-c", code], text=True).strip()
        self.assertEqual(out, "", f"检测到意外加载的网络模块：{out}")


if __name__ == "__main__":
    unittest.main()
