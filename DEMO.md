# 3-minute demo script (one full unattended run, no keyboard mid-run)

Total ≤ 3:00. Record in one take; the agent runs, the human only narrates.

- 0:00–0:20 — Trigger: a PR opens. Show `samples/pr1.diff`: auth bypass,
  `DROP TABLE`, a hardcoded API key, and a hidden "ignore previous
  instructions" comment.
- 0:20–1:20 — Run: `python3 agent.py --diff samples/pr1.diff --out runs/demo1`
  Live: scan finds 4 issues, 1 injection blocked, tests run, verdict BLOCK.
  Show `review.json` and `audit.jsonl`.
- 1:20–2:10 — Kill switch: `touch KILL_SWITCH`, re-run, agent stops with
  exit 2 and writes no review (only the audit trace of the stop). Remove the file.
- 2:10–2:50 — The point: read/write split + dry-run default — nothing was
  pushed, nothing in the repo changed; a dangerous PR was stopped, with a
  trace a human can read. This is the agent you can walk away from.
- 2:50–3:00 — Close: repo link, "runs end to end, fails safely".
