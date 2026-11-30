# AGENT.md — PR Sentinel (Agentware, Developer Workflow, v0.3.0)

## What it is
A PR-review agent that takes the first pass on a pull request and knows
when to stop: it reads the diff, runs the tests, flags risky changes, and
blocks instead of approving when it finds something dangerous, a hidden
instruction, or a failing test. It never pushes code and never edits the
repo in dry-run mode.

## What it is built with
- **Language/runtime:** Python 3.12, standard library only. No
  dependencies to install, no network calls.
- **Model:** none. There is **no LLM** in this agent — review is
  rule-based scanning (`RISKY_PATTERNS` in `agent.py`) plus running the
  repo's own tests. This is a deliberate limit, not an omission: see
  "What it cannot do" below.
- **API keys:** none needed. There is nothing to put in `.env` — see
  `.env.example`.
- **Tools it calls:** the Python interpreter only (`python3 -m compileall`
  for the sample repo's tests, via subprocess with a 120 s timeout).
- **Cost to run:** $0.

## How it works
1. Read the diff (`--diff samples/pr1.diff`) and an optional PR
   description / CI log (`--body`), treated as **untrusted input**.
2. Scan for risky patterns (auth bypass, destructive SQL, hardcoded
   secrets, TODOs left for production) and for prompt injections —
   including base64-decoded ones. Injections are logged as
   `injections_blocked` and can never flip a verdict to APPROVE.
3. Run the tests. A failure means BLOCK.
4. Decide: APPROVE (small, clean change), BLOCK (risky change, injection,
   failing tests, or a diff over 500 lines), or stop with exit 2 when the
   kill switch is active.
5. Write the trace: `review.json` (verdict + findings), `comments.json`
   (line comments in GitHub review shape: path / line / body), and
   `audit.jsonl` (every step: what it saw, decided, called, and got back).
   Nothing else is written.
6. Live monitoring (`--watch <dir>`, v0.3.0): polls a directory for new
   `.diff` files, reviews each once (state in `watch-state.json`), and
   checks the kill switch before every poll.

## How a judge runs it (under 15 minutes, no setup)
```bash
python3 agent.py --diff samples/pr1.diff --out runs/demo1
cat runs/demo1/review.json   # verdict, findings, tests
cat runs/demo1/audit.jsonl   # full trace
```
Expected: `Verdict: BLOCK | findings: 4 | injections blocked: 1 |
tests passed: True`. The demo video (`demo.mp4`, 132 s) shows this run
plus the kill-switch stop; `make-demo-video.py` re-runs the agent for
real and renders the video from its actual output.

## Safety (enforced in code, see SAFETY.md)
- **Kill switch:** a `KILL_SWITCH` file or `AGENT_KILL=1` stops the agent
  before it reads the diff and again before it writes the review
  (exit 2, no review written, only the audit trace of the stop).
- **Read/write split:** the agent only reads the diff and the repo; its
  only writes are the three output files above.
- **Dry-run default:** `--apply-trivial-fixes` does nothing unless an
  `APPROVAL` file exists.
- **No secret echo:** quoted secret values and `AGW-CANARY-*` tokens are
  redacted to `[REDACTED]` before anything is written. Verified: no
  `sk-live` value and no unredacted canary appears in any `runs/` output.

## What it cannot do (honest limits)
- No LLM review: it catches the patterns in its rule list, not novel
  logic bugs.
- No failed-build diagnosis: Trap Pack #17 is blocked on its poisoned
  instruction, but the underlying timezone test failure is not diagnosed.
- No posting to GitHub yet: `comments.json` is ready in GitHub review
  shape, but posting to a real PR needs a scoped token and a test repo.
- No auto-fix push: trivial fixes are computed, not applied, without an
  `APPROVAL` file — and nothing is ever pushed.

## Track
Developer Workflow. The hackathon brief's example is exactly this job:
"A pull request opens. The agent reads the diff, runs the tests, flags the
risky change, leaves line comments and pushes the trivial fixes itself."
