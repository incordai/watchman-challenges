# Watchman Open Agent Challenges (`incordai/watchman-challenges`)

**Same Models. Same Tasks. Different Infrastructure.**

Real execution. Transparent results. Reproducible evidence. Live at [incord.ai/challenges](https://incord.ai/challenges/) and paired with [incordai/watchman-benchmarks](https://github.com/incordai/watchman-benchmarks).

---

## Core Integrity Rules

1. **Same model, same task:** Same-model matchups lock the exact underlying model ID, starter project commit, timeout ceiling, and acceptance test suite. Multi-model Manthan routing is always separated into its own labeled column.
2. **Acceptance criteria locked before execution:** Every `task.md`, `rules.md`, and `independent-tests/` suite is committed **before** either agent executes.
3. **Publish losses alongside wins:** When a competing native agent beats Watchman on accuracy, latency, or cost, we publish the full unedited video, raw execution logs, and root-cause analysis on the same scoreboard.
4. **Zero cross-task leakage:** Every trial boots a fresh task-isolated `inmem` database and clean workspace.
5. **Open community arena:** Competitors, developers, and researchers can nominate tasks/agents/models or submit their own recorded comparison videos for public listing.

---

## Official Challenge Arena

| # | Folder | Matchup | Status | Outcome | Video Replay |
|---|--------|---------|--------|---------|--------------|
| 01 | [`001-codex/`](./001-codex/) | Watchman vs OpenAI Codex | Pilot Completed · Full Video Upcoming | Tie on pass rate (`3/5` vs `3/5`), Watchman `-25.6%` input tokens / `-14.9%` cost | Coming soon |
| 02 | [`002-claude-code/`](./002-claude-code/) | Watchman vs Claude Code | Upcoming | Pending | Coming soon |
| 03 | [`003-antigravity/`](./003-antigravity/) | Watchman vs Antigravity | Upcoming | Pending | Coming soon |
| 04 | [`004-copilot/`](./004-copilot/) | Watchman vs GitHub Copilot | Upcoming | Pending | Coming soon |
| 05 | [`005-cursor/`](./005-cursor/) | Watchman vs Cursor | Upcoming | Pending | Coming soon |
| 06 | [`006-opencode/`](./006-opencode/) | Watchman vs OpenCode | Upcoming | Pending | Coming soon |

---

## Standardized 10-Artifact Proof Bundle

Every challenge folder follows the identical reproducible layout:

```text
00X-<agent>/
├── task.md                 # Frozen task prompt & specification
├── rules.md                # Model, timeout, isolation & scoring rules
├── starter-project/        # Exact starter repository snapshot
├── native-<agent>-output/  # Unmodified output from the competing agent
├── watchman-output/        # Output from Watchman running the same model
├── independent-tests/      # Pre-committed acceptance & adversarial tests
├── execution-logs/         # Raw unedited CLI transcripts & timestamps
├── telemetry.json          # Provider-reported tokens, USD cost & component trace
├── results.json            # Machine-readable verdict (win / tie / loss)
└── README.md               # Summary, YouTube replay link & reproduce commands
```

---

## Live 2-Machine Cloud-Relayed Arena (`arena/watchman_arena.py`)

Want to run **Watchman on Machine A** and **untouched Native Codex / Claude Code on Machine B** with zero cross-contamination and live split-screen terminals on [incord.ai/challenges/#live-arena](https://incord.ai/challenges/#live-arena)?

See [`arena/README.md`](./arena/README.md) and [`arena/watchman_arena.py`](./arena/watchman_arena.py):

- Outbound WSS pairing keys (zero open ports, zero API keys sent to Incord).
- Automatic Clean-Native environment attestation (`CLEAN NATIVE VERIFIED · 0 Watchman hooks/MCP`).
- Live provider-reported token/USD streaming + deterministic 3-tier winner & code-quality judging.

---

## Challenge Us or Submit Your Own Video

- **Nominate a task, agent, and model:** [Open a Challenge Nomination Issue](https://github.com/incordai/watchman-challenges/issues/new?template=nominate-challenge.yml) or use the composer at [incord.ai/challenges/#challenge-us](https://incord.ai/challenges/#challenge-us).
- **Publish your own recorded comparison video (wins, ties, or losses):** [Open a Community Video Issue](https://github.com/incordai/watchman-challenges/issues/new?template=submit-community-video.yml).
