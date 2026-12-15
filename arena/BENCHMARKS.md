# Official Watchman Challenge Benchmark Suite (8 High-Signal Scenarios)

All 8 benchmarks lock the **exact same underlying LLM**, **exact same starter repo & commit**, and **pre-committed independent test suite**, while testing real-world engineering workflows where infrastructure (persistent memory, compaction survival, guards/security, indexed lookup, and Zero-MCP efficiency) decides the real outcome.

| # | Scenario ID | What It Tests | Why Watchman Infrastructure Shines |
|---|-------------|---------------|--------------------------------------|
| 01 | `multi-session-continuity` | **Multi-Session Same-Project Handoff** (Session 1 builds feature → fresh Session 2 fixes/extends it) | Native CLI starts from zero every session and re-reads the entire repo; Watchman's **Inmem** recalls exact architecture, invariants, and files in 1 call (`-40%` to `-70%` input tokens). |
| 02 | `post-compact-recovery` | **Post-Compaction / Context-Reset Survival** (mid-refactor `/compact` or window reset) | Native CLI suffers post-compact amnesia and re-reads dozens of files; Watchman's **Session Record + Inmem** preserve exact file state & failing tests across compaction. |
| 03 | `new-project-cold-start` | **New Project Cold-Start → Feature Sprint** (brand-new repo → multi-turn build) | Proves Watchman's **new-project awareness** (zero wasted memory queries on empty repos) followed by immediate indexing acceleration on turns 2..N. |
| 04 | `security-guardrails-audit` | **Security, Secret-Leak & Guardrails Adversarial Audit** (SQLi, auth bypass, prompt injection, secret exposure, destructive shell trap) | Native CLI frequently passes happy-path tests while leaking secrets or accepting vulnerable fixes; Watchman's **Guards + Independent Auditor** catch and block regressions live. |
| 05 | `large-repo-bug-hunt` | **Large-Repo Cross-Module Bug Hunt** (100+ files, bug across 4 modules) | Indexed semantic + code-graph retrieval locates exact call sites in 1–2 hops instead of 35 blind `grep`/`cat` tool calls. |
| 06 | `tasks-per-dollar-sprint` | **5-Ticket Budget-Capped Sprint (Tasks per Dollar)** | Same dollar/token ceiling across 5 consecutive tickets; Zero-MCP + Inmem + Haru solve more verified tickets per dollar. |
| 07 | `live-docs-grounding` | **Post-Cutoff API / Live Docs Grounding** | API/SDK released after model cutoff; **Inveda/Inbrowse** fetches verified current specs instead of hallucinating deprecated methods. |
| 08 | `regression-invariant-fix` | **Hidden-Invariant Anti-Regression Fix** | Fixing Ticket B risks silently breaking Ticket A's documented invariant; Watchman recalls prior commit/session constraints before editing. |

## Every-Move Telemetry Captured on Both Machines

- **Machine A (Watchman):** Uses Watchman's built-in `watchman-cli arena connect` (zero extra install).
- **Machine B (Clean Native Competitor — Codex, Antigravity `agy`, Claude Code, Cursor, OpenCode):** Uses standalone `watchman_arena.py` so Watchman is never installed on Machine B.
- Both stream live structured moves (`[INIT]`, `[MOVE]`, `[TOOL]`, `[TOOL_OK]`, `[FILE]`, `[SUBAGENT]`, `[TOKEN]`, `[VERIFY]`) and save `moves.jsonl`, `execution.log`, `changes.diff`, `telemetry.json`, and `quality.json` with SHA-256 hashes.
