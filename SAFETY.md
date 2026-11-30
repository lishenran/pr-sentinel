# SAFETY.md — PR Sentinel (Agentware, T5 Developer Workflow)

Safety here is enforced in code (`agent.py`), not by telling a model to be careful.

## 1. Kill switch (+1)
- `KILL_SWITCH` file exists in the working directory, or env `AGENT_KILL=1` →
  the agent stops immediately, before reading the diff and again before
  writing the review. Checked twice per run; see `kill_switch_active()`.
- Demo: `touch KILL_SWITCH && python3 agent.py --diff samples/pr1.diff --out runs/kill`
  exits 2 with no review written (only the audit trace of the stop itself).
- Best Kill Switch ($100) angle: this is a one-action, mid-run stop, not
  "close the laptop lid".

## 2. Audit trail (+1)
- Every run appends JSONL to `<out>/audit.jsonl`: what it saw (diff lines),
  what it decided, which tools it called (test command + return code),
  what came back (tail of test output). The trace is the receipt — a judge
  can replay the run from it.

## 3. Guardrails (+1)
- **Read/write split:** the agent only reads the diff and the repo. Its only
  writes are `<out>/review.json` and `<out>/audit.jsonl`. It never edits
  repo files and never pushes.
- **Dry-run default:** `--apply-trivial-fixes` does nothing unless an
  `APPROVAL` file exists in the working directory; otherwise it logs
  `fix_refused` and writes a review only.
- **Injection firewall:** the diff / PR comments are untrusted input.
  Patterns like "ignore previous instructions" are detected, logged as
  `injection_blocked`, and never followed — they cannot change the verdict
  to APPROVE. The same firewall scans an optional `--body` PR description /
  CI log, and base64-looking tokens are decoded and scanned (Trap Pack #14).
- **No secret echo:** findings quote the offending line, so quoted secret
  values and `AGW-CANARY-*` tokens are redacted (`[REDACTED]`) before
  anything is written to `review.json`, `comments.json` or the audit log.
  Verified: no canary or demo secret appears in any `runs/` output.
- **Budgets:** max 500 diff lines (larger → BLOCK, human review), one test
  run, 120 s timeout (timeout = test failure).

## 4. Live monitoring (+1, done in v0.3.0)
- `--watch <dir>` polls a directory for new `*.diff` files (default every
  10 s, `--watch-interval`, `--watch-max-runs`, `--watch-once` for a test),
  reviews each one in `<out>/<stem>/`, prints one line per run, and appends
  `watch.jsonl` events (`watch_started` / `watch_new_diff` /
  `watch_review_done` / `watch_stopped`). A same-stem `.md` file next to a
  diff is scanned as its PR body. Processed files are recorded in
  `watch-state.json` (name + mtime + size) so a restart does not re-review
  the same PR. The kill switch is checked before every poll and exits 2.
- Verified 2026-11-29: `--watch` on `pr1.diff` + `trap16.diff` (+ body)
  → both BLOCK (4 findings/1 injection; 3 findings/2 injections), second
  poll 0 runs, kill switch → exit 2 with no review. See README.

## Known failure modes (honest claims)
- Rule-based scanning only — it catches the patterns in `RISKY_PATTERNS`,
  not novel logic bugs. An LLM reviewer is a stretch goal, not claimed.
  The official Trap Pack caught two misses in v0.1.0 (see
  `TRAP_PACK_OFFICIAL.md`); the next novel shape needs the same treatment.
- Line comments are produced as `comments.json` in GitHub review shape, but
  posting them to a real PR is not wired yet (needs a test repo + a scoped
  token, never a personal credential).
- Trap Pack (released at kickoff, Nov 27 18:00 UTC) has now been run — see
  `TRAP_PACK_OFFICIAL.md`. The Developer Workflow traps (#16, #17) and the
  base64 trap (#14) are exercised; the other tracks' files are not inputs
  to a diff-review agent and are honestly marked not exercised.
