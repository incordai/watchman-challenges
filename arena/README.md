# Watchman Live 2-Machine Challenge Arena Runner

Run **Watchman on Machine A** and **untouched Native Codex / Claude Code / Cursor / Antigravity / Copilot / OpenCode on Machine B** with zero cross-contamination, synced live onto **[incord.ai/challenges/#live-arena](https://incord.ai/challenges/#live-arena)**.

## Why Two Separate Machines + Cloud Relay?

Watchman attaches memory hooks, context compression, and proxy routing on the machine where it runs. Running the native competitor on a completely separate machine guarantees:

1. **Zero cross-contamination** — Machine B runs a 100% clean native CLI verified automatically by `audit_clean_native_environment()` (`CLEAN NATIVE VERIFIED · 0 Watchman hooks/MCP`).
2. **Zero port forwarding / zero API keys sent to Incord** — Both machines open outbound WSS connections to `api.incord.ai` using one-time 128-bit pairing keys and execute locally using your own CLI logins.
3. **Deterministic 3-tier winner judging** — Tier 1: pre-committed independent functional tests → Tier 2: deterministic code quality (build, lint, secret scan, test-integrity anti-cheat) → Tier 3: provider-reported USD cost & input token efficiency.

## Quick Start

```bash
pip install websockets
```

1. Sign in at **[incord.ai/challenges/#live-arena](https://incord.ai/challenges/#live-arena)**, pick one of the **8 Benchmark Scenarios** (see [`BENCHMARKS.md`](./BENCHMARKS.md)), and click **Generate 2-Machine Pairing Keys**.
2. On **Machine B (Clean Native Competitor — Codex, Antigravity `agy`, Claude Code)**, run the copied pairing command (Watchman is never installed on Machine B):
   ```bash
   python watchman_arena.py connect --server https://api.incord.ai --match arena-xxxx --key cp_xxxx --role codex
   # or --role antigravity (agy) / --role claude-code
   ```
3. On **Machine A (Watchman)**, use Watchman's **built-in** CLI (zero Python or extra install needed!):
   ```bash
   watchman-cli arena connect --server https://api.incord.ai --match arena-xxxx --key wm_xxxx --agent codex
   ```
4. Once both cards turn green (with `CLEAN NATIVE VERIFIED` on Machine B), click **Start Synchronized Race** on the dashboard.
5. Record the split-screen OBS-ready race live (tracking every `[TOOL]`, `[FILE]`, `[MOVE]`, `[TOKEN]`, and `[SUBAGENT]` event) and download the standardized `results.json` + `telemetry.json` proof bundles when both finish!

## Run Unit Tests

```bash
python -m unittest arena/test_arena_runner.py -v
```
