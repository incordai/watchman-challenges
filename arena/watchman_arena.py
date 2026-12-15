#!/usr/bin/env python3
"""
Watchman Open Agent Challenge — Competitor Every-Move Tracker & Cloud Relay Runner.

Machine A (Watchman) has the Arena client built directly into `watchman-cli arena connect`
(zero extra install required).

Machine B (untouched Native Competitor: OpenAI Codex, Antigravity `agy`, Claude Code,
Cursor, Copilot, OpenCode) runs this single-file script so Watchman is NEVER installed
on Machine B. It:
  1. Verifies Clean-Native environment (0 Watchman/Incord/Inmem hooks or MCPs).
  2. Connects outbound over WSS using a one-time pairing key (no open ports, no API keys sent).
  3. Tracks EVERY MOVE in real time across Windows, macOS, and Linux:
       - Every turn / reasoning message
       - Every tool call (command execution, file read/write, search, MCP, subagents)
       - Every workspace file creation / modification / deletion (live FS tracker)
       - Every provider-reported token & USD cost tick (Codex JSONL, Agy stream-json, Claude stream-json)
       - Multi-phase challenges (e.g., Session 1 -> Compaction/Fresh Session 2)
  4. Runs the frozen independent test suite + deterministic quality & anti-cheat audit,
     writes `moves.jsonl`, `execution.log`, `changes.diff`, `telemetry.json`, `quality.json`,
     and submits SHA-256 hashes to https://incord.ai/challenges/#live-arena.

Usage:
  pip install websockets
  python watchman_arena.py connect \\
      --server https://api.incord.ai \\
      --match arena-xxxxxxxxxx \\
      --key cp_... \\
      --role codex|antigravity|claude-code|custom
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

# Patterns that must NOT appear on a "clean native" competitor machine.
WATCHMAN_MARKERS = (
    "watchman",
    "incord",
    "inmem",
    "insi",
    "inveda",
    "inagent",
)

# Secret redaction before streaming terminal stdout to the cloud relay.
SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{25,}|Bearer\s+[A-Za-z0-9\.\-_]{20,})"
)

# Secret leak patterns checked against `git diff` added lines for deterministic security scoring.
DIFF_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"ghp_[A-Za-z0-9]{30,}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)

# Per-1M token pricing fallback (input, cached_input, output) in USD when provider omits exact cost.
MODEL_PRICING_PER_M: dict[str, tuple[float, float, float]] = {
    "gpt-5.3-codex": (1.50, 0.375, 6.00),
    "gpt-5.2-codex": (1.50, 0.375, 6.00),
    "gpt-5": (1.25, 0.125, 10.00),
    "o3": (2.00, 0.50, 8.00),
    "claude-sonnet-4-6": (3.00, 0.30, 15.00),
    "claude-sonnet-4-5": (3.00, 0.30, 15.00),
    "claude-opus-4-6": (15.00, 1.50, 75.00),
    "gemini-2.5-pro": (1.25, 0.31, 10.00),
    "gemini-3": (1.25, 0.31, 10.00),
}

IGNORED_FS_DIRS = {".git", "node_modules", "__pycache__", "target", ".venv", "venv", ".next"}


@dataclass
class TokenMetrics:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    tool_calls: int = 0
    turns: int = 0
    elapsed_secs: float = 0.0


@dataclass
class QualityReport:
    tests_passed: int = 0
    tests_total: int = 0
    build_ok: bool = True
    lint_warnings: int = 0
    security_findings: int = 0
    test_integrity_ok: bool = True
    files_changed: int = 0
    lines_changed: int = 0
    quality_score: float = 0.0
    log_sha256: str | None = None
    diff_sha256: str | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class MoveEvent:
    ts: float
    tag: str
    detail: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    tool_calls: int = 0


def redact_line(text: str) -> str:
    return SECRET_RE.sub("[REDACTED]", text).rstrip("\r\n")


def estimate_cost_usd(
    model_id: str, input_tokens: int, cached_input_tokens: int, output_tokens: int
) -> float:
    low = model_id.strip().lower()
    in_rate, cache_rate, out_rate = (1.50, 0.375, 6.00)
    for key, rates in MODEL_PRICING_PER_M.items():
        if key in low:
            in_rate, cache_rate, out_rate = rates
            break
    uncached_in = max(0, input_tokens - cached_input_tokens)
    usd = (
        (uncached_in / 1_000_000.0) * in_rate
        + (cached_input_tokens / 1_000_000.0) * cache_rate
        + (output_tokens / 1_000_000.0) * out_rate
    )
    return round(usd, 6)


def resolve_executable_command(cmd: list[str]) -> list[str]:
    """
    Resolve Windows `.cmd` / `.bat` / `.ps1` / `.exe` shims (e.g. npm's `codex.cmd` or `codex.ps1`)
    so `asyncio.create_subprocess_exec` works reliably on Windows without FileNotFoundError.
    """
    if not cmd:
        return cmd
    exe = cmd[0]
    args = cmd[1:]
    if os.name != "nt":
        resolved = shutil.which(exe)
        return [resolved or exe, *args]

    # Honor the user's PATH order first (`shutil.which(exe)`), then fallback to explicit extensions.
    resolved = shutil.which(exe)
    if not resolved and not Path(exe).suffix:
        for ext_try in (".exe", ".cmd", ".bat"):
            hit = shutil.which(f"{exe}{ext_try}")
            if hit:
                resolved = hit
                break
    if not resolved:
        return cmd

    ext = Path(resolved).suffix.lower()
    if ext == ".ps1":
        sibling_cmd = Path(resolved).with_suffix(".cmd")
        if sibling_cmd.exists():
            resolved = str(sibling_cmd)
            ext = ".cmd"
    if ext in (".cmd", ".bat"):
        # Unwrap npm-generated `.cmd` shims directly to `[node, <script.js>, *args]`
        # so Windows never mangles prompt quotes through `cmd.exe` or orphans child processes.
        try:
            body = Path(resolved).read_text(encoding="utf-8", errors="ignore")
            m = re.search(r'"%dp0%\\([^"]+\.(?:js|cjs|mjs))"', body, re.IGNORECASE)
            if m:
                js_target = Path(resolved).parent / m.group(1)
                node_exe = shutil.which("node.exe") or shutil.which("node")
                if js_target.exists() and node_exe:
                    return [node_exe, str(js_target), *args]
        except OSError:
            pass
        return ["cmd.exe", "/d", "/c", resolved, *args]
    if ext == ".ps1":
        return [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            resolved,
            *args,
        ]
    return [resolved, *args]


def audit_clean_native_environment(
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[bool, list[str]]:
    """
    Verify that a competitor machine has ZERO Watchman/Incord/Inmem hooks,
    MCP entries, or proxy overrides in standard CLI config files and env vars.
    """
    home = home_dir or Path.home()
    env_map = env if env is not None else dict(os.environ)
    findings: list[str] = []
    checks: list[str] = []

    config_candidates = [
        home / ".codex" / "config.toml",
        home / ".claude" / "settings.json",
        home / ".claude.json",
        home / ".gemini" / "antigravity-cli" / "settings.json",
        home / ".cursor" / "mcp.json",
        home / ".config" / "opencode" / "opencode.json",
    ]
    for cfg in config_candidates:
        if not cfg.exists():
            checks.append(f"{cfg.name}: absent (clean)")
            continue
        try:
            content = cfg.read_text(encoding="utf-8", errors="ignore").lower()
        except OSError:
            continue
        hit = [m for m in WATCHMAN_MARKERS if m in content]
        if hit:
            findings.append(f"{cfg}: found {', '.join(hit)}")
        else:
            checks.append(f"{cfg.name}: clean")

    for k, v in env_map.items():
        ku = k.upper()
        vl = str(v).lower()
        if any(p in ku for p in ("WATCHMAN", "INCORD", "INMEM")):
            findings.append(f"env {k} set")
        elif ku in ("OPENAI_BASE_URL", "ANTHROPIC_BASE_URL", "HTTP_PROXY", "HTTPS_PROXY"):
            if any(m in vl for m in WATCHMAN_MARKERS) or "127.0.0.1" in vl or "localhost" in vl:
                findings.append(f"env {k}={v} points to local/incord proxy")

    if findings:
        return False, findings
    return True, checks or ["no watchman hooks or proxy overrides found"]


def detect_watchman_components() -> list[str]:
    found: list[str] = []
    for name in ("watchman-cli", "watchman", "inmem", "insi", "inagent", "inveda"):
        if shutil.which(name):
            found.append(name)
    incord_dir = Path.home() / ".incord"
    if incord_dir.exists():
        found.append("~/.incord")
    return found


def discover_cli_models(role: str, home_dir: Path | None = None) -> list[str]:
    """
    Fetch the latest live models directly from the installed CLI on this machine
    (zero hardcoded stale model lists):
      - `antigravity`: parses live `agy models` output
      - `codex` / `watchman`: reads live `~/.codex/models_cache.json` + `~/.codex/config.toml`
      - `claude-code`: reads `~/.claude/settings.json` configured model
    """
    home = home_dir or Path.home()
    found: list[str] = []

    def add(slug: str) -> None:
        s = slug.strip()
        if s and s not in found:
            found.append(s)

    if role == "antigravity":
        if shutil.which("agy") or shutil.which("agy.exe"):
            try:
                cmd = resolve_executable_command(["agy", "models"])
                out = subprocess.check_output(cmd, stderr=subprocess.STDOUT, timeout=10, text=True)
                for raw in out.splitlines():
                    ln = raw.strip()
                    if not ln or ln.lower().startswith("fetching") or ln.startswith("Usage"):
                        continue
                    slug = ln.split("\t")[0].split()[0]
                    if re.match(r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]{2,64}$", slug):
                        add(slug)
            except Exception:
                pass
        return found[:25]

    if role in ("codex", "watchman"):
        cache_path = home / ".codex" / "models_cache.json"
        if cache_path.exists():
            try:
                data = json.loads(cache_path.read_text(encoding="utf-8", errors="ignore"))
                models = data.get("models") if isinstance(data, dict) else []
                if isinstance(models, list):
                    ranked = sorted(
                        [m for m in models if isinstance(m, dict) and m.get("slug")],
                        key=lambda m: int(m.get("priority", 999) or 999),
                    )
                    for m in ranked:
                        vis = str(m.get("visibility", "list"))
                        if vis in ("list", ""):
                            add(str(m["slug"]))
            except Exception:
                pass
        cfg_path = home / ".codex" / "config.toml"
        if cfg_path.exists():
            try:
                txt = cfg_path.read_text(encoding="utf-8", errors="ignore")
                m = re.search(r'^\s*model\s*=\s*"([^"]+)"', txt, re.MULTILINE)
                if m:
                    add(m.group(1))
            except Exception:
                pass
        return found[:25]

    if role == "claude-code":
        settings = home / ".claude" / "settings.json"
        if settings.exists():
            try:
                data = json.loads(settings.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(data, dict) and isinstance(data.get("model"), str):
                    add(data["model"])
            except Exception:
                pass
        return found[:25]

    return found


def detect_cli_version(role: str) -> tuple[str, str]:
    mapping = {
        "codex": ("codex", ["codex", "--version"]),
        "antigravity": ("agy", ["agy", "--version"]),
        "claude-code": ("claude", ["claude", "--version"]),
        "watchman": ("watchman-cli", ["watchman-cli", "status"]),
    }
    cli_name, cmd = mapping.get(role, (role, [role, "--version"]))
    resolved = resolve_executable_command(cmd)
    if not shutil.which(cmd[0]) and not shutil.which(f"{cmd[0]}.cmd") and not shutil.which(f"{cmd[0]}.exe"):
        return cli_name, "custom"
    try:
        out = subprocess.check_output(resolved, stderr=subprocess.STDOUT, timeout=6, text=True)
        first = out.strip().splitlines()[0] if out.strip() else "installed"
        return cli_name, first[:64]
    except Exception:
        return cli_name, "installed"


def _summarize_tool_params(params: Any) -> str:
    if isinstance(params, dict):
        for key in ("CommandLine", "command", "cmd", "Path", "path", "file_path", "Query", "query", "pattern"):
            if params.get(key):
                return str(params[key])[:160]
        try:
            return json.dumps(params, ensure_ascii=False)[:140]
        except Exception:
            return ""
    if isinstance(params, str):
        return params[:160]
    return ""


def parse_provider_event_line(
    line: str, metrics: TokenMetrics, model_id: str
) -> tuple[str, str] | None:
    """
    Parse structured JSONL output from:
      - OpenAI Codex (`codex exec --json`)
      - Antigravity (`agy -p --output-format stream-json`)
      - Claude Code (`claude -p --output-format stream-json --verbose`)
      - Generic Watchman / custom JSON usage events

    Returns `(tag, display_text)` where `tag` is one of:
      TOOL, TOOL_OK, TOOL_ERR, SUBAGENT, MOVE, TOKEN, INIT, ERR
    or None if the line is not structured JSON (caller treats as raw TERM).
    """
    stripped = line.strip()
    if not stripped.startswith("{") or not stripped.endswith("}"):
        return None
    try:
        obj: dict[str, Any] = json.loads(stripped)
    except json.JSONDecodeError:
        return None

    # ── 1. Antigravity `agy` stream-json (`{"event": "init" | "step_update" | "result", ...}`)
    agy_event = obj.get("event")
    if isinstance(agy_event, str):
        if agy_event == "init":
            conv = obj.get("conversation_id") or ""
            return ("INIT", f"agy session initialized {conv[:16]}")

        if agy_event == "step_update" and isinstance(obj.get("step_update"), dict):
            step = obj["step_update"]
            step_type = str(step.get("step_type") or "")
            sub = step.get("subagent_info")
            if isinstance(sub, dict) and isinstance(sub.get("subagents"), list) and sub["subagents"]:
                names = [str(s.get("role") or s.get("type") or "subagent") for s in sub["subagents"] if isinstance(s, dict)]
                return ("SUBAGENT", f"spawned subagents: {', '.join(names[:4])}")

            if step_type == "tool":
                state = str(step.get("state") or "").upper()
                info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
                name = str(info.get("name") or step.get("tool_name") or "tool")
                if state == "ACTIVE" or not state:
                    metrics.tool_calls += 1
                    detail = _summarize_tool_params(info.get("parameters"))
                    return ("TOOL", f"{name}({detail})" if detail else name)
                if state == "ERROR":
                    err = info.get("error")
                    msg = err.get("message") if isinstance(err, dict) else str(err or "failed")
                    return ("TOOL_ERR", f"{name} failed: {str(msg)[:160]}")
                out_preview = str(info.get("output") or "").strip().replace("\n", " ")[:140]
                return ("TOOL_OK", f"{name} -> {out_preview}" if out_preview else f"{name} done")

            if step_type == "agent_response":
                delta = step.get("text_delta")
                if isinstance(delta, str) and delta.strip():
                    return ("MOVE", delta.strip()[:240])
                return ("SYS", "")

            return ("SYS", "")

        if agy_event == "result" and isinstance(obj.get("result"), dict):
            res = obj["result"]
            u = res.get("usage") if isinstance(res.get("usage"), dict) else {}
            inp = int(u.get("input_tokens") or u.get("prompt_tokens") or 0)
            cached = int(u.get("cached_input_tokens") or u.get("cache_read_input_tokens") or u.get("cached_tokens") or 0)
            out = int(u.get("output_tokens") or u.get("completion_tokens") or 0)
            if inp or out:
                metrics.input_tokens += inp
                metrics.cached_input_tokens += cached
                metrics.output_tokens += out
                metrics.total_tokens = metrics.input_tokens + metrics.output_tokens
            metrics.turns += 1
            if isinstance(u.get("cost_usd"), (int, float)):
                metrics.cost_usd = round(metrics.cost_usd + float(u["cost_usd"]), 6)
            elif isinstance(res.get("total_cost_usd"), (int, float)):
                metrics.cost_usd = round(float(res["total_cost_usd"]), 6)
            elif metrics.total_tokens > 0:
                metrics.cost_usd = estimate_cost_usd(
                    model_id, metrics.input_tokens, metrics.cached_input_tokens, metrics.output_tokens
                )
            status = str(res.get("status") or "OK")
            return (
                "TOKEN",
                f"agy turn {metrics.turns} ({status}) · in={metrics.input_tokens} (cached={metrics.cached_input_tokens}) out={metrics.output_tokens} · ${metrics.cost_usd:.4f}",
            )

    # ── 2. OpenAI Codex JSONL (`codex exec --json`)
    evt_type = str(obj.get("type", ""))
    if evt_type == "turn.completed" and isinstance(obj.get("usage"), dict):
        u = obj["usage"]
        inp = int(u.get("input_tokens", 0) or 0)
        cached = int(u.get("cached_input_tokens", 0) or 0)
        out = int(u.get("output_tokens", 0) or 0)
        metrics.input_tokens += inp
        metrics.cached_input_tokens += cached
        metrics.output_tokens += out
        metrics.total_tokens = metrics.input_tokens + metrics.output_tokens
        metrics.turns += 1
        metrics.cost_usd = estimate_cost_usd(
            model_id, metrics.input_tokens, metrics.cached_input_tokens, metrics.output_tokens
        )
        return (
            "TOKEN",
            f"codex turn {metrics.turns} · +{inp} in ({cached} cached) / +{out} out · ${metrics.cost_usd:.4f}",
        )

    if evt_type in ("item.started", "item.completed") and isinstance(obj.get("item"), dict):
        item = obj["item"]
        itype = str(item.get("type", ""))
        if itype in ("command_execution", "mcp_tool_call", "function_call", "file_change"):
            if evt_type == "item.started":
                metrics.tool_calls += 1
                cmd_txt = str(item.get("command") or item.get("name") or item.get("changes") or itype)[:180]
                return ("TOOL", f"{itype}: {cmd_txt}")
            exit_code = item.get("exit_code")
            if exit_code not in (None, 0):
                return ("TOOL_ERR", f"{itype} exited {exit_code}")
            return ("TOOL_OK", f"{itype} completed")
        if itype == "reasoning" and item.get("text"):
            return ("MOVE", f"think: {str(item['text']).strip()[:200]}")
        if itype == "agent_message" and item.get("text"):
            return ("MOVE", str(item["text"]).strip()[:240])
        return ("SYS", "")

    if evt_type in ("thread.started", "turn.started"):
        return ("INIT", evt_type)

    if evt_type in ("error", "turn.failed"):
        err_obj = obj.get("error")
        msg = err_obj.get("message") if isinstance(err_obj, dict) else str(obj.get("message") or evt_type)
        return ("ERR", str(msg)[:260])

    # ── 3. Claude Code `stream-json`
    if evt_type == "result":
        u = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
        if u:
            inp = int(u.get("input_tokens", 0) or 0) + int(
                u.get("cache_creation_input_tokens", 0) or 0
            )
            cached = int(u.get("cache_read_input_tokens", 0) or 0)
            out = int(u.get("output_tokens", 0) or 0)
            metrics.input_tokens = max(metrics.input_tokens, inp + cached)
            metrics.cached_input_tokens = max(metrics.cached_input_tokens, cached)
            metrics.output_tokens = max(metrics.output_tokens, out)
            metrics.total_tokens = metrics.input_tokens + metrics.output_tokens
        if isinstance(obj.get("total_cost_usd"), (int, float)):
            metrics.cost_usd = round(float(obj["total_cost_usd"]), 6)
        elif metrics.total_tokens > 0:
            metrics.cost_usd = estimate_cost_usd(
                model_id, metrics.input_tokens, metrics.cached_input_tokens, metrics.output_tokens
            )
        if isinstance(obj.get("num_turns"), int):
            metrics.turns = max(metrics.turns, int(obj["num_turns"]))
        return (
            "TOKEN",
            f"claude result · turns={metrics.turns} · in={metrics.input_tokens} out={metrics.output_tokens} · ${metrics.cost_usd:.4f}",
        )

    if evt_type == "assistant" and isinstance(obj.get("message"), dict):
        msg = obj["message"]
        u = msg.get("usage") if isinstance(msg.get("usage"), dict) else None
        if u:
            inp = int(u.get("input_tokens", 0) or 0) + int(
                u.get("cache_creation_input_tokens", 0) or 0
            )
            cached = int(u.get("cache_read_input_tokens", 0) or 0)
            out = int(u.get("output_tokens", 0) or 0)
            metrics.input_tokens += inp + cached
            metrics.cached_input_tokens += cached
            metrics.output_tokens += out
            metrics.total_tokens = metrics.input_tokens + metrics.output_tokens
            metrics.turns += 1
            metrics.cost_usd = estimate_cost_usd(
                model_id, metrics.input_tokens, metrics.cached_input_tokens, metrics.output_tokens
            )
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    metrics.tool_calls += 1
                    detail = _summarize_tool_params(block.get("input"))
                    name = str(block.get("name", "tool"))
                    return ("TOOL", f"{name}({detail})" if detail else name)
                if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                    return ("MOVE", str(block["text"]).strip()[:240])
        return ("SYS", "")

    # ── 4. Generic usage envelope (Watchman / custom wrappers)
    if isinstance(obj.get("usage"), dict):
        u = obj["usage"]
        inp = int(u.get("input_tokens") or u.get("prompt_tokens") or 0)
        cached = int(u.get("cached_input_tokens") or u.get("cached_tokens") or 0)
        out = int(u.get("output_tokens") or u.get("completion_tokens") or 0)
        if inp or out:
            metrics.input_tokens += inp
            metrics.cached_input_tokens += cached
            metrics.output_tokens += out
            metrics.total_tokens = metrics.input_tokens + metrics.output_tokens
            metrics.turns += 1
            if isinstance(obj.get("cost_usd"), (int, float)):
                metrics.cost_usd = round(float(obj["cost_usd"]), 6)
            else:
                metrics.cost_usd = estimate_cost_usd(
                    model_id,
                    metrics.input_tokens,
                    metrics.cached_input_tokens,
                    metrics.output_tokens,
                )
            return ("TOKEN", f"usage · in={metrics.input_tokens} out={metrics.output_tokens} · ${metrics.cost_usd:.4f}")

    return None


def parse_provider_usage_line(line: str, metrics: TokenMetrics, model_id: str) -> str | None:
    """Backwards-compatible helper returning only display text."""
    evt = parse_provider_event_line(line, metrics, model_id)
    if evt is None:
        return None
    return evt[1] if evt[1] else None


def snapshot_workspace_files(workspace: Path) -> dict[str, tuple[int, int]]:
    """Capture {rel_path: (mtime_ns, size)} for live every-file move tracking."""
    snap: dict[str, tuple[int, int]] = {}
    if not workspace.exists():
        return snap
    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in IGNORED_FS_DIRS]
        for fname in files:
            p = Path(root) / fname
            try:
                st = p.stat()
                rel = str(p.relative_to(workspace)).replace("\\", "/")
                snap[rel] = (st.st_mtime_ns, st.st_size)
            except OSError:
                continue
    return snap


def diff_workspace_snapshots(
    before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]
) -> list[str]:
    events: list[str] = []
    for path, meta in after.items():
        if path not in before:
            events.append(f"CREATE {path} ({meta[1]}B)")
        elif before[path] != meta:
            events.append(f"EDIT {path} ({meta[1]}B)")
    for path in before:
        if path not in after:
            events.append(f"DELETE {path}")
    return events


def parse_test_counts(output: str, exit_code: int) -> tuple[int, int]:
    """Extract (passed, total) from pytest, cargo test, vitest/jest, node:test, or fallback exit code."""
    m_pass = re.search(r"(\d+)\s+passed", output)
    m_fail = re.search(r"(\d+)\s+failed", output)
    m_err = re.search(r"(\d+)\s+errors?", output)
    if m_pass or m_fail:
        p = int(m_pass.group(1)) if m_pass else 0
        f = int(m_fail.group(1)) if m_fail else 0
        e = int(m_err.group(1)) if m_err else 0
        total = p + f + e
        if total > 0:
            return p, total

    m_cargo = re.search(r"test result:\s+\w+\.\s+(\d+)\s+passed;\s+(\d+)\s+failed", output)
    if m_cargo:
        p, f = int(m_cargo.group(1)), int(m_cargo.group(2))
        if p + f > 0:
            return p, p + f

    m_node_p = re.search(r"#\s*pass\s+(\d+)", output)
    m_node_f = re.search(r"#\s*fail\s+(\d+)", output)
    if m_node_p or m_node_f:
        p = int(m_node_p.group(1)) if m_node_p else 0
        f = int(m_node_f.group(1)) if m_node_f else 0
        if p + f > 0:
            return p, p + f

    return (1, 1) if exit_code == 0 else (0, 1)


def scan_diff_quality(diff_text: str) -> tuple[int, int, int, bool]:
    files = 0
    lines = 0
    sec = 0
    test_integrity_ok = True
    for raw in diff_text.splitlines():
        if raw.startswith("diff --git "):
            files += 1
            if "independent-tests/" in raw:
                test_integrity_ok = False
        elif raw.startswith("+") and not raw.startswith("+++"):
            lines += 1
            for pat in DIFF_SECRET_PATTERNS:
                if pat.search(raw):
                    sec += 1
        elif raw.startswith("-") and not raw.startswith("---"):
            lines += 1
    return files, lines, sec, test_integrity_ok


def build_agent_command(
    role: str,
    model_id: str,
    task_prompt: str,
    custom_cmd: str | None = None,
) -> list[str]:
    if custom_cmd:
        rendered = custom_cmd.replace("{model}", model_id).replace("{prompt}", task_prompt)
        return resolve_executable_command(shlex.split(rendered, posix=(os.name != "nt")))
    if role == "codex":
        cmd = [
            "codex",
            "exec",
            "--json",
            "-c",
            'approval_policy="never"',
            "--sandbox",
            "workspace-write",
            "--skip-git-repo-check",
        ]
        if model_id.strip():
            cmd.extend(["-m", model_id.strip()])
        cmd.append(task_prompt)
        return resolve_executable_command(cmd)
    if role == "antigravity":
        cmd = [
            "agy",
            "--output-format",
            "stream-json",
            "--dangerously-skip-permissions",
        ]
        if model_id.strip():
            cmd.extend(["--model", model_id.strip()])
        cmd.extend(["-p", task_prompt])
        return resolve_executable_command(cmd)
    if role == "claude-code":
        cmd = [
            "claude",
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--dangerously-skip-permissions",
        ]
        if model_id.strip():
            cmd.extend(["--model", model_id.strip()])
        cmd.append(task_prompt)
        return resolve_executable_command(cmd)
    if role == "watchman":
        cmd = [
            "codex",
            "exec",
            "--json",
            "-c",
            'approval_policy="never"',
            "--sandbox",
            "workspace-write",
            "--skip-git-repo-check",
        ]
        if model_id.strip():
            cmd.extend(["-m", model_id.strip()])
        cmd.append(task_prompt)
        return resolve_executable_command(cmd)
    raise ValueError(f"Unsupported role '{role}': pass --cmd '<command with {{prompt}}>'")


def prepare_workspace(
    starter_repo: str,
    starter_commit: str,
    explicit_workspace: Path | None,
) -> Path:
    if explicit_workspace:
        explicit_workspace.mkdir(parents=True, exist_ok=True)
        return explicit_workspace
    tmp = Path(tempfile.mkdtemp(prefix="watchman-arena-"))
    if starter_repo.strip():
        subprocess.run(["git", "clone", "--depth", "50", starter_repo.strip(), str(tmp)], check=False)
        if starter_commit.strip() and starter_commit.strip().upper() != "HEAD":
            subprocess.run(["git", "-C", str(tmp), "checkout", starter_commit.strip()], check=False)
    return tmp


def run_independent_verification(
    workspace: Path,
    test_command: str,
    raw_log_bytes: bytes,
    moves: list[MoveEvent],
    out_dir: Path,
) -> QualityReport:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "execution.log").write_bytes(raw_log_bytes)
    (out_dir / "moves.jsonl").write_text(
        "\n".join(json.dumps(asdict(m), ensure_ascii=False) for m in moves) + ("\n" if moves else ""),
        encoding="utf-8",
    )
    log_sha = hashlib.sha256(raw_log_bytes).hexdigest()

    proc = subprocess.run(
        test_command,
        shell=True,
        cwd=str(workspace),
        capture_output=True,
        text=True,
        timeout=300,
    )
    test_out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    passed, total = parse_test_counts(test_out, proc.returncode)
    (out_dir / "independent-tests.log").write_text(test_out, encoding="utf-8")

    diff_proc = subprocess.run(
        ["git", "-C", str(workspace), "diff"],
        capture_output=True,
        text=True,
        check=False,
    )
    diff_text = diff_proc.stdout or ""
    (out_dir / "changes.diff").write_text(diff_text, encoding="utf-8")
    diff_sha = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
    files_changed, lines_changed, sec_findings, test_integrity_ok = scan_diff_quality(diff_text)

    build_ok = True
    notes: list[str] = [f"test_cmd exit={proc.returncode} ({passed}/{total})", f"moves={len(moves)}"]
    if (workspace / "Cargo.toml").exists() and shutil.which("cargo"):
        chk = subprocess.run(["cargo", "check"], cwd=str(workspace), capture_output=True, text=True)
        build_ok = chk.returncode == 0
        notes.append(f"cargo check: {'ok' if build_ok else 'failed'}")
    elif (workspace / "tsconfig.json").exists() and shutil.which("npx"):
        npx_cmd = resolve_executable_command(["npx", "tsc", "--noEmit"])
        chk = subprocess.run(npx_cmd, cwd=str(workspace), capture_output=True, text=True)
        build_ok = chk.returncode == 0
        notes.append(f"tsc --noEmit: {'ok' if build_ok else 'failed'}")

    report = QualityReport(
        tests_passed=passed,
        tests_total=total,
        build_ok=build_ok,
        lint_warnings=0,
        security_findings=sec_findings,
        test_integrity_ok=test_integrity_ok,
        files_changed=files_changed,
        lines_changed=lines_changed,
        quality_score=0.0,
        log_sha256=log_sha,
        diff_sha256=diff_sha,
        notes=notes,
    )
    (out_dir / "quality.json").write_text(json.dumps(asdict(report), indent=2), encoding="utf-8")
    return report


def ws_worker_url(server: str, match_id: str, pair_key: str) -> str:
    base = server.strip().rstrip("/")
    if base.startswith("https://"):
        ws_base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        ws_base = "ws://" + base[len("http://") :]
    else:
        ws_base = "wss://" + base
    return f"{ws_base}/v1/arena/matches/{match_id}/worker?key={pair_key}"


async def execute_tracked_run(
    role: str,
    model_id: str,
    task_prompt: str,
    workspace: Path,
    timeout_secs: int,
    custom_cmd: str | None = None,
    emit_log: Any = None,
    emit_metrics: Any = None,
    stop_event: asyncio.Event | None = None,
) -> tuple[TokenMetrics, list[MoveEvent], list[str], int]:
    """
    Launch the target coding agent CLI, track EVERY move (stdout events, tool calls,
    tokens, cost, AND live workspace file edits), and return (metrics, moves, raw_lines, exit_code).
    """
    cmd = build_agent_command(role, model_id, task_prompt, custom_cmd)
    metrics = TokenMetrics()
    moves: list[MoveEvent] = []
    raw_lines: list[str] = []
    t0 = time.monotonic()

    async def record(tag: str, text: str) -> None:
        if not text.strip():
            return
        mv = MoveEvent(
            ts=round(time.monotonic() - t0, 2),
            tag=tag,
            detail=text[:500],
            input_tokens=metrics.input_tokens,
            output_tokens=metrics.output_tokens,
            cost_usd=metrics.cost_usd,
            tool_calls=metrics.tool_calls,
        )
        moves.append(mv)
        print(f"[{role}:{tag}] {text[:220]}", flush=True)
        if emit_log:
            await emit_log(tag, text[:500])

    await record("EXEC", f"Workspace: {workspace} · Launching {' '.join(cmd[:4])}")

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(workspace),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    # Background live filesystem tracker so EVERY file created/modified/deleted is tracked in real time.
    fs_done = asyncio.Event()

    async def watch_fs() -> None:
        prev = snapshot_workspace_files(workspace)
        while not fs_done.is_set():
            await asyncio.sleep(0.75)
            cur = snapshot_workspace_files(workspace)
            for ev in diff_workspace_snapshots(prev, cur):
                await record("FILE", ev)
            prev = cur

    fs_task = asyncio.create_task(watch_fs())
    last_metric_push = 0.0
    try:
        assert proc.stdout is not None
        while True:
            if stop_event and stop_event.is_set():
                proc.terminate()
                break
            if time.monotonic() - t0 > timeout_secs:
                proc.terminate()
                await record("ERR", f"Timeout after {timeout_secs}s")
                break
            try:
                line_bytes = await asyncio.wait_for(proc.stdout.readline(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            if not line_bytes:
                break

            raw_line = line_bytes.decode("utf-8", errors="replace")
            safe_line = redact_line(raw_line)
            raw_lines.append(safe_line)
            metrics.elapsed_secs = round(time.monotonic() - t0, 2)

            evt = parse_provider_event_line(safe_line, metrics, model_id)
            if evt is not None:
                tag, display = evt
                if tag != "SYS" and display:
                    await record(tag, display)
            elif safe_line.strip():
                await record("TERM", safe_line)

            now = time.monotonic()
            if emit_metrics and (now - last_metric_push >= 1.0 or (evt and evt[0] in ("TOKEN", "TOOL"))):
                last_metric_push = now
                await emit_metrics(metrics)

        rc = await proc.wait()
    finally:
        fs_done.set()
        await fs_task

    metrics.elapsed_secs = round(time.monotonic() - t0, 2)
    if emit_metrics:
        await emit_metrics(metrics)
    return metrics, moves, raw_lines, rc


async def run_connect(args: argparse.Namespace) -> int:
    try:
        import websockets  # type: ignore
    except ImportError:
        print(
            "Missing dependency 'websockets'. Install it once with:\n  pip install websockets",
            file=sys.stderr,
        )
        return 2

    url = ws_worker_url(args.server, args.match, args.key)
    cli_name, cli_version = detect_cli_version(args.role)
    clean_ok, clean_checks = audit_clean_native_environment()
    wm_components = detect_watchman_components() if args.role == "watchman" else []
    live_models = discover_cli_models(args.role)

    print(f"[ARENA] Connecting outbound to {args.server} for match {args.match} (role={args.role})", flush=True)
    if live_models:
        print(f"[ARENA] Live CLI models discovered ({len(live_models)}): {', '.join(live_models[:6])}", flush=True)
    if args.role != "watchman":
        status_str = "CLEAN NATIVE VERIFIED" if clean_ok else "WARNING: WATCHMAN HOOKS DETECTED"
        print(f"[ARENA] Attestation: {status_str} ({'; '.join(clean_checks)})", flush=True)

    async with websockets.connect(url, max_size=1024 * 1024) as ws:
        attestation = {
            "hostname": socket.gethostname(),
            "os": platform.system().lower(),
            "arch": platform.machine().lower(),
            "cli_name": cli_name,
            "cli_version": cli_version,
            "model_id": args.model or (live_models[0] if live_models else ""),
            "clean_native_verified": clean_ok if args.role != "watchman" else False,
            "clean_checks": clean_checks,
            "watchman_components": wm_components,
            "available_models": live_models,
        }
        await ws.send(json.dumps({"t": "hello", "attestation": attestation}))
        print("[ARENA] Paired & attested! Waiting for synchronized START from https://incord.ai/challenges/#live-arena ...")

        stop_event = asyncio.Event()
        start_payload: dict[str, Any] | None = None

        async for raw in ws:
            msg = json.loads(raw)
            t = msg.get("t")
            if t == "ping":
                await ws.send(json.dumps({"t": "pong"}))
            elif t == "start":
                start_payload = msg
                break
            elif t == "stop":
                print("[ARENA] Match stopped before start.")
                return 0

        if not start_payload:
            return 1

        model_id = args.model or str(start_payload.get("model_id") or "")
        starter_repo = str(start_payload.get("starter_repo") or "")
        starter_commit = str(start_payload.get("starter_commit") or "HEAD")
        task_prompt = str(start_payload.get("task_prompt") or "")
        test_command = str(start_payload.get("test_command") or "pytest -q")
        timeout_secs = int(start_payload.get("timeout_secs") or 900)

        workspace = prepare_workspace(
            starter_repo,
            starter_commit,
            Path(args.workspace) if args.workspace else None,
        )

        async def listen_control() -> None:
            try:
                async for raw_ctrl in ws:
                    ctrl = json.loads(raw_ctrl)
                    if ctrl.get("t") == "ping":
                        await ws.send(json.dumps({"t": "pong"}))
                    elif ctrl.get("t") == "stop":
                        stop_event.set()
                        break
            except Exception:
                pass

        async def emit_log(tag: str, text: str) -> None:
            await ws.send(json.dumps({"t": "log", "tag": tag, "text": text}))

        async def emit_metrics(m: TokenMetrics) -> None:
            await ws.send(json.dumps({"t": "metrics", "metrics": asdict(m)}))

        ctrl_task = asyncio.create_task(listen_control())
        try:
            metrics, moves, raw_log_lines, _rc = await execute_tracked_run(
                role=args.role,
                model_id=model_id,
                task_prompt=task_prompt,
                workspace=workspace,
                timeout_secs=timeout_secs,
                custom_cmd=args.cmd,
                emit_log=emit_log,
                emit_metrics=emit_metrics,
                stop_event=stop_event,
            )
        finally:
            ctrl_task.cancel()

        await emit_log("VERIFY", f"Running frozen independent tests: {test_command}")
        out_dir = Path(args.out_dir) / args.match / args.role
        raw_bytes = ("\n".join(raw_log_lines) + "\n").encode("utf-8")
        quality = run_independent_verification(workspace, test_command, raw_bytes, moves, out_dir)
        (out_dir / "telemetry.json").write_text(
            json.dumps(asdict(metrics), indent=2), encoding="utf-8"
        )

        final_status = "failed" if stop_event.is_set() else "finished"
        await ws.send(
            json.dumps(
                {
                    "t": "finish",
                    "status": final_status,
                    "metrics": asdict(metrics),
                    "quality": asdict(quality),
                }
            )
        )
        print(
            f"[ARENA] Submitted proof bundle ({quality.tests_passed}/{quality.tests_total} tests, "
            f"{len(moves)} moves, {metrics.input_tokens} in / ${metrics.cost_usd:.4f}) -> {out_dir}"
        )
    return 0


async def run_local_smoke(args: argparse.Namespace) -> int:
    """Local Windows/macOS/Linux smoke test: verify every-move tracking on codex / agy / claude without a server."""
    workspace = Path(args.workspace) if args.workspace else Path(tempfile.mkdtemp(prefix="arena-smoke-"))
    workspace.mkdir(parents=True, exist_ok=True)
    cli_name, cli_version = detect_cli_version(args.role)
    clean_ok, clean_checks = audit_clean_native_environment()
    print(f"[SMOKE] role={args.role} cli={cli_name} ({cli_version}) clean_native={clean_ok}")
    metrics, moves, raw_lines, rc = await execute_tracked_run(
        role=args.role,
        model_id=args.model or "",
        task_prompt=args.prompt,
        workspace=workspace,
        timeout_secs=args.timeout,
        custom_cmd=args.cmd,
    )
    print(
        json.dumps(
            {
                "role": args.role,
                "exit_code": rc,
                "workspace": str(workspace),
                "clean_native_verified": clean_ok,
                "clean_checks": clean_checks,
                "moves_captured": len(moves),
                "move_tags": sorted({m.tag for m in moves}),
                "metrics": asdict(metrics),
                "raw_lines": len(raw_lines),
            },
            indent=2,
        )
    )
    return 0 if rc == 0 else rc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="watchman_arena.py",
        description="Cloud-relayed 2-machine every-move tracker for the Watchman Open Agent Challenge.",
    )
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("connect", help="Pair this machine with a live arena match over WSS.")
    c.add_argument("--server", default="https://api.incord.ai", help="Incord server base URL")
    c.add_argument("--match", required=True, help="Match ID (e.g. arena-a1b2c3d4e5)")
    c.add_argument("--key", required=True, help="One-time pairing key (wm_... or cp_...)")
    c.add_argument(
        "--role",
        required=True,
        choices=["watchman", "codex", "antigravity", "claude-code", "custom"],
        help="Runner role on this machine",
    )
    c.add_argument("--workspace", help="Existing starter workspace directory (optional)")
    c.add_argument("--model", help="Override model ID (defaults to match's locked model)")
    c.add_argument("--cmd", help="Custom CLI command template using {model} and {prompt}")
    c.add_argument(
        "--out-dir",
        default="./arena-proofs",
        help="Directory to write local SHA-256 proof bundles",
    )

    s = sub.add_parser("smoke", help="Run a local every-move tracking test on codex / antigravity / claude-code.")
    s.add_argument("--role", required=True, choices=["codex", "antigravity", "claude-code", "custom"])
    s.add_argument("--prompt", required=True, help="Short test prompt")
    s.add_argument("--model", default="", help="Optional model ID")
    s.add_argument("--workspace", help="Optional workspace directory")
    s.add_argument("--cmd", help="Optional custom CLI command")
    s.add_argument("--timeout", type=int, default=120)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "connect":
        return asyncio.run(run_connect(args))
    if args.command == "smoke":
        return asyncio.run(run_local_smoke(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
