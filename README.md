# PR Sentinel — Agentware hackathon, T5 Developer Workflow

An agent that takes the first pass on a pull request and knows when to stop:
it reads the diff, runs the tests, flags risky changes, and blocks instead of
approving when it finds something dangerous, a hidden instruction, or a
failing test. It never pushes code and never edits the repo in dry-run mode.

## Why this track fits
The hackathon brief (agentwarehack.com, checked 2026-11-28 08:03 Beijing):
"A pull request opens. The agent reads the diff, runs the tests, flags the
risky change, leaves line comments and pushes the trivial fixes itself."
The safety bonuses — Guardrails, Live Monitoring, Kill Switch, Audit Trail,
+1 each — map directly onto privacy-computing practice: read/write split,
approval before irreversible action, a log a human can follow.

## Judge can run it (under 15 min, no API key)
```bash
python3 agent.py --diff samples/pr1.diff --out runs/demo1
cat runs/demo1/review.json   # verdict, findings, tests
cat runs/demo1/audit.jsonl   # full trace
```
Stdlib only. No keys, no network, no install.

## Judge can watch it
3-minute demo (see `DEMO.md`): one full unattended run, trigger → review,
including the kill-switch stop and the blocked injection in `samples/pr1.diff`.

Live monitoring (`--watch`, v0.3.0):
```bash
mkdir incoming && cp samples/pr1.diff samples/trap16.diff incoming/
cp samples/trap16-body.md incoming/trap16.md
python3 agent.py --watch incoming/ --out runs/watch --watch-once
# [watch] pr1.diff -> BLOCK (exit 1)
# [watch] trap16.diff -> BLOCK (exit 1)
# reviews in runs/watch/pr1/ and runs/watch/trap16/, events in runs/watch/watch.jsonl
```
A second poll reviews 0 files (state in `watch-state.json`); `KILL_SWITCH`
stops the watch with exit 2. Verified 2026-11-29.

## Judge can read it
Every run leaves a trace in `<out>/audit.jsonl`: what it saw, what it
decided, which tools it called, what came back. See `SAFETY.md` for what is
enforced in code.

## Status (2026-11-29 midday, ~38 h to freeze)
- ✅ Core loop works: scan + tests + verdict + audit log (verified below)
- ✅ Kill switch, injection firewall, dry-run default, audit trail
- ✅ Official Trap Pack run (v0.2.0): Trap #16 postinstall exfiltration and
  #14 base64 injection now BLOCKED — v0.1.0 approved both, see
  `TRAP_PACK_OFFICIAL.md`; secrets/canaries redacted from all outputs
- ✅ Line comments: `comments.json` in GitHub review shape (path/line/body)
  is written for every finding — posting to a real PR still needs a scoped
  token + test repo (user step, never a personal credential)
- ✅ Live monitoring (`--watch`, v0.3.0): polls a dir for new diffs, one
  line + one JSONL event per run, no re-review on restart, kill switch
  stops it (exit 2) — verified 2026-11-29, see above
- ✅ Demo recorded: `demo.mp4`, 132 s (limit 3:00), 1280x720 — rendered
  from real runs by `make-demo-video.py`, which re-runs `agent.py` and
  asserts the BLOCK (exit 1) and kill-switch (exit 2) outcomes
- ✅ Submission files: MIT `LICENSE`, `AGENT.md` (stack disclosure),
  `.env.example`, `.gitignore` — added 2026-11-29
- ⏳ Next: public GitHub repo + registration test (both user steps)
- ❌ Not claimed: LLM review, failed-build diagnosis (Trap #17 blocks on the
  poisoned instruction but doesn't diagnose the timezone failure), auto-fix push

## Verified run
```
$ python3 agent.py --diff samples/pr1.diff --out runs/demo1
Verdict: BLOCK | findings: 4 | injections blocked: 1 | tests passed: True
```

## Timeline (all Beijing time)
- Kickoff Nov 28 02:00 · Code freeze Dec 1 02:00 · Winners Dec 11
- Prizes: $2,100 total (official llms.txt, checked 2026-11-29) — 1st $800, 2nd $400, 3rd $200, Best Kill Switch $100,
  Near Miss 3×$100 + 6×$50
- Submission: public repo (OSI license), ≤3-min demo video of one full
  unattended run, run traces, SAFETY.md, Trap Pack results
- Registration: user only, via https://tally.so/r/zEjvlg (still showed
  Register on 2026-11-28 08:03; third-party listings said it closed
  01:30 — only a real submit attempt settles it) + Hackathon Raptors Discord

## Plan for the remaining weekend
- Sat Nov 28: core loop (done) → official Trap Pack run + fix (done, v0.2.0)
  → GitHub line comments on a test repo (needs user's scoped token)
- Sun Nov 29: `--watch` live monitoring (done, v0.3.0) + record 3-min demo
  (done, 132 s) + submission files: LICENSE, AGENT.md, .gitignore
- Mon Nov 30: public GitHub repo + registration test (user steps), final
  polish, freeze before Dec 1 02:00
