# Challenge 001 — Watchman vs OpenAI Codex (Fairness Rules)

1. **Identical model & starter commit:** Both Native Codex CLI and Watchman execute on the exact same OpenAI model ID and identical `starter-project/` commit.
2. **Pre-committed acceptance tests:** Every test in `independent-tests/` is frozen and committed before execution starts.
3. **Zero cross-task leakage:** Watchman runs against a clean, task-isolated Inmem project database.
4. **Full transparency:** Unedited `execution-logs/`, provider-reported `telemetry.json`, `results.json`, and the YouTube side-by-side replay are published regardless of win, tie, or loss.
