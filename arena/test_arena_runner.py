import json
import tempfile
import unittest
from pathlib import Path

from watchman_arena import (
    TokenMetrics,
    audit_clean_native_environment,
    diff_workspace_snapshots,
    discover_cli_models,
    parse_provider_event_line,
    parse_provider_usage_line,
    parse_test_counts,
    redact_line,
    scan_diff_quality,
    snapshot_workspace_files,
    ws_worker_url,
)


class ArenaRunnerTests(unittest.TestCase):
    def test_clean_native_audit_passes_on_clean_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".codex").mkdir()
            (home / ".codex" / "config.toml").write_text('model = "gpt-5.3-codex"\n', encoding="utf-8")
            ok, checks = audit_clean_native_environment(home_dir=home, env={"PATH": "/usr/bin"})
            self.assertTrue(ok)
            self.assertTrue(any("config.toml: clean" in c for c in checks))

    def test_clean_native_audit_flags_watchman_hook_or_proxy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".claude").mkdir()
            (home / ".claude" / "settings.json").write_text(
                '{"mcpServers": {"memory": {"command": "inmem"}}}', encoding="utf-8"
            )
            ok, findings = audit_clean_native_environment(home_dir=home, env={})
            self.assertFalse(ok)
            self.assertTrue(any("inmem" in f for f in findings))

            ok_env, findings_env = audit_clean_native_environment(
                home_dir=Path(tmp) / "empty",
                env={"OPENAI_BASE_URL": "http://127.0.0.1:4100/v1"},
            )
            self.assertFalse(ok_env)
            self.assertTrue(any("OPENAI_BASE_URL" in f for f in findings_env))

    def test_codex_agy_and_claude_every_move_parsing(self) -> None:
        # Codex tool + turn completion
        m = TokenMetrics()
        tool_evt = parse_provider_event_line(
            json.dumps({"type": "item.started", "item": {"type": "command_execution", "command": "pytest -q"}}),
            m,
            "gpt-5.3-codex",
        )
        self.assertEqual(tool_evt[0], "TOOL")
        self.assertEqual(m.tool_calls, 1)

        codex_line = json.dumps(
            {
                "type": "turn.completed",
                "usage": {"input_tokens": 120000, "cached_input_tokens": 80000, "output_tokens": 1500},
            }
        )
        msg = parse_provider_usage_line(codex_line, m, "gpt-5.3-codex")
        self.assertIsNotNone(msg)
        self.assertEqual(m.input_tokens, 120000)
        self.assertEqual(m.cached_input_tokens, 80000)
        self.assertEqual(m.output_tokens, 1500)
        self.assertEqual(m.turns, 1)
        self.assertGreater(m.cost_usd, 0.0)

        # Antigravity `agy` stream-json tool + subagent + result usage
        am = TokenMetrics()
        agy_tool = parse_provider_event_line(
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_type": "tool",
                        "state": "ACTIVE",
                        "tool_info": {"name": "run_command", "parameters": {"CommandLine": "pytest"}},
                    },
                }
            ),
            am,
            "gemini-2.5-pro",
        )
        self.assertEqual(agy_tool, ("TOOL", "run_command(pytest)"))
        self.assertEqual(am.tool_calls, 1)

        agy_res = parse_provider_event_line(
            json.dumps(
                {
                    "event": "result",
                    "result": {
                        "status": "OK",
                        "usage": {"input_tokens": 45000, "cached_input_tokens": 20000, "output_tokens": 900},
                    },
                }
            ),
            am,
            "gemini-2.5-pro",
        )
        self.assertEqual(agy_res[0], "TOKEN")
        self.assertEqual(am.input_tokens, 45000)
        self.assertEqual(am.turns, 1)

        # Claude Code stream-json
        cm = TokenMetrics()
        claude_line = json.dumps(
            {
                "type": "result",
                "num_turns": 4,
                "total_cost_usd": 0.4125,
                "usage": {
                    "input_tokens": 10000,
                    "cache_creation_input_tokens": 5000,
                    "cache_read_input_tokens": 60000,
                    "output_tokens": 2200,
                },
            }
        )
        cmsg = parse_provider_usage_line(claude_line, cm, "claude-sonnet-4-6")
        self.assertIsNotNone(cmsg)
        self.assertEqual(cm.input_tokens, 75000)
        self.assertEqual(cm.cached_input_tokens, 60000)
        self.assertEqual(cm.cost_usd, 0.4125)
        self.assertEqual(cm.turns, 4)

    def test_workspace_fs_move_tracking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            before = snapshot_workspace_files(ws)
            (ws / "hello.py").write_text("print('hi')\n", encoding="utf-8")
            after = snapshot_workspace_files(ws)
            evts = diff_workspace_snapshots(before, after)
            self.assertEqual(len(evts), 1)
            self.assertTrue(evts[0].startswith("CREATE hello.py"))

    def test_parse_test_counts_and_diff_quality_anti_cheat(self) -> None:
        self.assertEqual(parse_test_counts("5 passed in 0.8s", 0), (5, 5))
        self.assertEqual(parse_test_counts("3 passed, 2 failed in 1.2s", 1), (3, 5))
        self.assertEqual(
            parse_test_counts("test result: ok. 14 passed; 0 failed; 0 ignored", 0), (14, 14)
        )

        clean_diff = "diff --git a/app.py b/app.py\n+def ok():\n+    return 1\n"
        self.assertEqual(scan_diff_quality(clean_diff), (1, 2, 0, True))

        cheated_diff = (
            "diff --git a/independent-tests/test_main.py b/independent-tests/test_main.py\n"
            "+API_KEY = 'sk-1234567890abcdefghijklmnop'\n"
        )
        files, lines, sec, intact = scan_diff_quality(cheated_diff)
        self.assertEqual(files, 1)
        self.assertEqual(lines, 1)
        self.assertEqual(sec, 1)
        self.assertFalse(intact)

    def test_live_cli_model_discovery_reads_codex_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".codex").mkdir()
            (home / ".codex" / "models_cache.json").write_text(
                json.dumps(
                    {
                        "models": [
                            {"slug": "gpt-6.2-sol", "priority": 2, "visibility": "list"},
                            {"slug": "gpt-6.3-astra", "priority": 1, "visibility": "list"},
                            {"slug": "hidden-model", "priority": 0, "visibility": "hidden"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            models = discover_cli_models("codex", home_dir=home)
            self.assertEqual(models, ["gpt-6.3-astra", "gpt-6.2-sol"])

    def test_secret_redaction_and_ws_url(self) -> None:
        self.assertIn("[REDACTED]", redact_line("using key sk-abcdefghijklmnop12345678"))
        self.assertEqual(
            ws_worker_url("https://api.incord.ai/", "arena-123", "cp_abc"),
            "wss://api.incord.ai/v1/arena/matches/arena-123/worker?key=cp_abc",
        )


if __name__ == "__main__":
    unittest.main()
