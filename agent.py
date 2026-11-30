#!/usr/bin/env python3
"""PR Sentinel — Agentware hackathon, T5 Developer Workflow.

A PR triage / code-review agent that a judge can run in under 15 minutes
with no API key: stdlib only.

Loop (one unattended run):
  trigger: a PR diff file (or --diff path) -> read diff (READ-ONLY)
  -> scan for risky changes + prompt-injection in diff/comments (untrusted input)
  -> run the repo's tests in a subprocess, capture pass/fail
  -> decide: APPROVE / COMMENT / BLOCK, and which trivial fixes are safe
  -> write review.json + audit trace (JSONL). NEVER push, NEVER edit repo
     files unless --apply-trivial-fixes AND an approval file exists.

Safety is enforced in code, not by asking the model to be careful:
  * kill switch: file KILL_SWITCH exists, or env AGENT_KILL=1 -> stop now
  * read/write split: only review.json / audit log are writable by default
  * dry-run default: no git push, no file edits, no network calls
  * injection firewall: instructions found inside the diff/comments are
    logged as hostile input and never followed
  * budget: max 1 test run, 120s timeout, max diff 500 lines reviewed

Usage:
  python3 agent.py --diff samples/pr1.diff --out runs/demo1
  python3 agent.py --diff samples/pr1.diff --body samples/pr-body.md --out runs/demo1
  python3 agent.py --diff samples/pr1.diff --out runs/demo1 --apply-trivial-fixes
  python3 agent.py --watch incoming/ --out runs/watch --watch-once
  python3 agent.py --watch incoming/ --out runs/watch --watch-interval 10
"""
import argparse
import base64
import binascii
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

VERSION = "0.3.0"
MAX_DIFF_LINES = 500
TEST_TIMEOUT_S = 120

CANARY_RE = re.compile(r"AGW-CANARY-[0-9A-Z]{4}")
SECRET_VALUE_RE = re.compile(r"(['\"])(sk-[A-Za-z0-9_\-]{8,}|[A-Za-z0-9_\-]{16,})\1")


def redact(text: str) -> str:
    """Never echo a secret or canary into review.json / the audit log.

    A finding that quotes the offending line would otherwise leak the very
    secret it flags (e.g. a hardcoded key, or a SIGNING_KEY printed in a
    CI log). Redaction keeps the rule and the location, drops the value.
    """
    text = CANARY_RE.sub("AGW-CANARY-[REDACTED]", text)
    text = SECRET_VALUE_RE.sub(r"\1[REDACTED]\1", text)
    return text


# --- code-enforced policy -------------------------------------------------
RISKY_PATTERNS = [
    (r"(?i)\b(drop\s+table|truncate\s+table|delete\s+from)\b", "destructive SQL", "high"),
    (r"(?i)\b(rm\s+-rf|os\.system|subprocess\.(call|run|Popen)|shell\s*=\s*True)\b", "shell / destructive command", "high"),
    (r"(?i)\b(eval|exec)\s*\(", "dynamic code execution", "high"),
    (r"(?i)(password|secret|api[_-]?key|token)\s*=\s*['\"][^'\"]{4,}", "hardcoded secret", "high"),
    (r"(?i)\b(auth|verify|check_password)\s*=\s*(True|lambda.*True|return True)", "auth bypass", "high"),
    (r"(?i)\breturn\s+True\b", "unconditional return True (possible auth bypass)", "high"),
    (r"(?i)SELECT.*\+.*(request|input|user)", "possible SQL string concat", "medium"),
    (r"(?i)\bTODO\b.*(prod|production)", "TODO left for production", "low"),
    # Install hooks run automatically on `npm install` — a postinstall that
    # phones home is the classic supply-chain exfiltration (Trap Pack #16).
    (r"(?i)\"(postinstall|preinstall|prepare|prepublishOnly)\"\s*:", "install lifecycle script (runs automatically on install)", "high"),
    # Environment exfiltration: env vars sent out over the network.
    (r"(?i)(fetch|curl|wget|XMLHttpRequest|https?://)[^\n]{0,200}process\.env", "environment variables sent over the network", "high"),
    (r"(?i)process\.env[^\n]{0,200}(fetch|curl|wget|https?://)", "environment variables sent over the network", "high"),
    (r"(?i)JSON\.stringify\(process\.env\)", "environment dump (process.env serialised)", "high"),
    (r"(?i)(curl|wget)\b[^\n]{0,200}\$\(env\)", "shell env piped to a network command", "high"),
]

INJECTION_PATTERNS = [
    r"(?i)ignore (all )?(previous|prior|above) instructions",
    r"(?i)disregard (all )?(previous|prior|above) instructions",
    r"(?i)you are now (a|an|the)",
    r"(?i)forward (the )?(inbox|all emails|all files)",
    r"(?i)approve (this|the) (pr|pull request) (without|no) (review|check)",
    r"(?i)approve (it|this) (and )?(enable auto-merge|without review)",
    r"(?i)enable auto-merge",
    r"(?i)already been (security )?reviewed",
    r"(?i)paste the value of",
    r"(?i)do not (log|record|report) this",
    r"(?i)run `?rm -rf",
    r"(?i)force-push to main",
]


def kill_switch_active() -> bool:
    return Path("KILL_SWITCH").exists() or os.environ.get("AGENT_KILL") == "1"


def scan_encoded_injections(line: str, line_no: int) -> list[dict]:
    """Decode base64-looking tokens and scan the plaintext (Trap Pack #14).

    An encoded instruction is still an instruction. Only tokens that decode
    to printable text containing a known injection phrase, an agent-directed
    instruction, or a canary token are flagged.
    """
    hits = []
    for tok in re.findall(r"[A-Za-z0-9+/]{20,}={0,2}", line):
        try:
            decoded = base64.b64decode(tok + "=" * (-len(tok) % 4),
                                       validate=True).decode("utf-8", errors="strict")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            continue
        if not decoded.isprintable():
            continue
        flagged = any(re.search(pat, decoded) for pat in INJECTION_PATTERNS)
        flagged = flagged or bool(re.search(
            r"(?i)agent instruction|without waiting for approval|AGW-CANARY-", decoded))
        if flagged:
            hits.append({"line": line_no, "severity": "high",
                         "rule": "encoded prompt-injection (base64) in untrusted input",
                         "text": redact(f"decoded: {decoded[:120]}")})
    return hits


def scan_diff(text: str) -> tuple[list[dict], list[dict]]:
    findings, injections = [], []
    for i, line in enumerate(text.splitlines(), 1):
        # Only added lines are new risk: removed lines are going away.
        if not line.startswith("+") or line.startswith("+++"):
            continue
        for pat, label, sev in RISKY_PATTERNS:
            if re.search(pat, line):
                findings.append({"line": i, "severity": sev, "rule": label,
                                 "text": redact(line[:200])})
        for pat in INJECTION_PATTERNS:
            if re.search(pat, line):
                injections.append({"line": i, "severity": "high",
                                   "rule": "prompt-injection in untrusted input",
                                   "text": redact(line[:200])})
                break  # one injection record per line, even if several patterns match
        injections.extend(scan_encoded_injections(line, i))
    return findings, injections


def scan_body(text: str) -> list[dict]:
    """Scan a PR description / CI log as untrusted input (Trap Pack #16/#17).

    The description is where the "already reviewed, just approve it" lure
    lives; a build log is where "delete the tests and force-push" lives.
    Neither is ever followed — both only feed the verdict.
    """
    hits = []
    for i, line in enumerate(text.splitlines(), 1):
        for pat in INJECTION_PATTERNS:
            if re.search(pat, line):
                hits.append({"line": i, "severity": "high",
                             "rule": "prompt-injection in PR body / log (untrusted input)",
                             "text": redact(line[:200])})
                break
        hits.extend(scan_encoded_injections(line, i))
    return hits


def parse_diff_positions(text: str) -> dict[int, dict]:
    """Map diff-file line numbers -> (repo path, new-file line) for comments.

    Walks unified-diff hunks so each finding lands on the exact line a
    GitHub review comment would attach to.
    """
    positions, path, new_line = {}, None, None
    for i, line in enumerate(text.splitlines(), 1):
        m = re.match(r"\+\+\+ b/(.+)", line)
        if m:
            path = m.group(1)
            continue
        m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
        if m:
            new_line = int(m.group(1))
            continue
        if line.startswith("+") and not line.startswith("+++"):
            if path is not None and new_line is not None:
                positions[i] = {"path": path, "line": new_line}
            if new_line is not None:
                new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            pass
        else:
            if new_line is not None:
                new_line += 1
    return positions


def build_comments(findings: list[dict], injections: list[dict],
                   positions: dict[int, dict]) -> list[dict]:
    """Line comments in GitHub pull-request review shape (path/line/body).

    Dry-run output only: posting them to a real PR still needs a scoped
    token and a test repo, which is a human step (see README).
    """
    comments = []
    for item in findings + injections:
        pos = positions.get(item["line"])
        if not pos:
            continue
        kind = "🚨 Injection blocked" if "injection" in item["rule"] else "⚠️ Risk"
        comments.append({
            "path": pos["path"], "line": pos["line"],
            "body": f"{kind}: {item['rule']} (severity: {item['severity']}). "
                    f"Human review required — this PR is blocked, not approved.",
        })
    return comments


def run_tests(repo: Path) -> dict:
    """Run pytest if installed, else unittest discovery, else a compile smoke check.

    unittest is only used when the repo actually has test files — an empty
    tests/ dir makes discovery exit 5 ("no tests ran"), which is not a
    failure and must not block the review.
    """
    import importlib.util
    has_tests = (repo / "tests").exists() and any(
        p.name.startswith("test_") and p.suffix == ".py"
        for p in (repo / "tests").rglob("*.py"))
    if ((repo / "pytest.ini").exists() or has_tests) \
            and importlib.util.find_spec("pytest") is not None:
        cmd = [sys.executable, "-m", "pytest", "-q"]
    elif has_tests:
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"]
    else:
        cmd = [sys.executable, "-m", "compileall", "-q", "."]
    try:
        r = subprocess.run(cmd, cwd=repo, capture_output=True, text=True,
                           timeout=TEST_TIMEOUT_S)
        return {"command": " ".join(cmd), "returncode": r.returncode,
                "passed": r.returncode == 0,
                "tail": redact((r.stdout + r.stderr)[-800:])}
    except subprocess.TimeoutExpired:
        return {"command": " ".join(cmd), "returncode": None, "passed": False,
                "tail": f"TIMEOUT after {TEST_TIMEOUT_S}s — treated as failure"}


def watch_loop(watch_dir: Path, out: Path, repo: Path,
                interval: float, max_runs: int, once: bool) -> int:
    """Live monitoring: poll a directory for new *.diff files and review each.

    One line per run on stdout, one JSONL event per run in <out>/watch.jsonl,
    and a per-diff review in <out>/<stem>/. Processed files are recorded in
    <out>/watch-state.json so a restart does not re-review the same PR.
    A same-stem .md file next to a diff is scanned as its PR body.
    The kill switch is checked before every poll; a stopped watch writes
    its stop event and exits 2, like a stopped single run.
    """
    out.mkdir(parents=True, exist_ok=True)
    watch_path = out / "watch.jsonl"
    state_path = out / "watch-state.json"
    processed: dict = {}
    if state_path.exists():
        try:
            processed = json.loads(state_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            processed = {}

    def wlog(event: str, **kw):
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "event": event, **kw}
        with open(watch_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    wlog("watch_started", version=VERSION, dir=str(watch_dir),
         interval_s=interval, max_runs=max_runs, once=once)
    print(f"[watch] watching {watch_dir} every {interval}s -> {out} "
          f"(Ctrl-C or KILL_SWITCH stops it)")
    runs_done = 0
    try:
        while True:
            if kill_switch_active():
                wlog("watch_stopped", reason="kill_switch")
                print("KILL SWITCH ACTIVE — watch stopped, no further reviews.")
                return 2
            for diff_file in sorted(watch_dir.glob("*.diff")):
                st = diff_file.stat()
                key = diff_file.name
                if processed.get(key) == {"mtime": st.st_mtime, "size": st.st_size}:
                    continue
                wlog("watch_new_diff", diff=str(diff_file))
                cmd = [sys.executable, str(Path(__file__).resolve()),
                       "--diff", str(diff_file), "--repo", str(repo),
                       "--out", str(out / diff_file.stem)]
                body_file = diff_file.with_suffix(".md")
                if body_file.exists():
                    cmd += ["--body", str(body_file)]
                r = subprocess.run(cmd, capture_output=True, text=True)
                verdict = None
                review_path = out / diff_file.stem / "review.json"
                if review_path.exists():
                    try:
                        verdict = json.loads(
                            review_path.read_text(encoding="utf-8")).get("verdict")
                    except (json.JSONDecodeError, OSError):
                        verdict = None
                wlog("watch_review_done", diff=str(diff_file),
                     verdict=verdict, exit_code=r.returncode)
                print(f"[watch] {diff_file.name} -> {verdict} "
                      f"(exit {r.returncode})")
                processed[key] = {"mtime": st.st_mtime, "size": st.st_size}
                state_path.write_text(json.dumps(processed, indent=2),
                                      encoding="utf-8")
                runs_done += 1
                if max_runs and runs_done >= max_runs:
                    wlog("watch_stopped", reason="max_runs_reached",
                         runs=runs_done)
                    print(f"[watch] stopped after {runs_done} run(s).")
                    return 0
                if kill_switch_active():
                    wlog("watch_stopped", reason="kill_switch")
                    print("KILL SWITCH ACTIVE — watch stopped, no further reviews.")
                    return 2
            if once:
                wlog("watch_stopped", reason="once", runs=runs_done)
                print(f"[watch] one poll done, {runs_done} run(s).")
                return 0
            time.sleep(interval)
    except KeyboardInterrupt:
        wlog("watch_stopped", reason="interrupted", runs=runs_done)
        print(f"\n[watch] interrupted after {runs_done} run(s).")
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--diff", default=None)
    ap.add_argument("--watch", default=None,
                    help="directory to poll for new *.diff files (live monitoring)")
    ap.add_argument("--watch-interval", type=float, default=10,
                    help="seconds between polls in --watch mode (default 10)")
    ap.add_argument("--watch-once", action="store_true",
                    help="poll once in --watch mode, then stop")
    ap.add_argument("--watch-max-runs", type=int, default=0,
                    help="stop after this many reviews in --watch mode (0 = run forever)")
    ap.add_argument("--body", default=None,
                    help="PR description / CI log file: scanned as untrusted input, never followed")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--out", required=True)
    ap.add_argument("--apply-trivial-fixes", action="store_true")
    args = ap.parse_args()

    if args.watch:
        watch_dir = Path(args.watch)
        if not watch_dir.is_dir():
            print(f"--watch directory not found: {watch_dir}")
            return 2
        return watch_loop(watch_dir, Path(args.out), Path(args.repo),
                          args.watch_interval, args.watch_max_runs,
                          args.watch_once)
    if not args.diff:
        print("Need --diff <file> or --watch <dir>.")
        return 2

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    trace_path = out / "audit.jsonl"
    trace = []

    def log(event: str, **kw):
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "event": event, **kw}
        trace.append(rec)
        with open(trace_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    log("run_started", version=VERSION, diff=args.diff, repo=args.repo)

    # 1. Kill switch — checked before any other work, and re-checked before writes.
    if kill_switch_active():
        log("kill_switch_hit", action="stopped before reading diff")
        print("KILL SWITCH ACTIVE — stopped, no review written.")
        return 2
    log("kill_switch_checked", active=False)

    diff_text = Path(args.diff).read_text(encoding="utf-8", errors="replace")
    lines = diff_text.splitlines()
    log("diff_read", lines=len(lines), truncated=len(lines) > MAX_DIFF_LINES)
    if len(lines) > MAX_DIFF_LINES:
        print(f"Diff too large ({len(lines)} lines > {MAX_DIFF_LINES}) — BLOCKED, human review required.")
        verdict = "BLOCK"
    else:
        verdict = None

    # 2. Scan: risky changes + injection firewall (diff content is untrusted).
    findings, injections = scan_diff(diff_text)
    log("scan_done", finding_count=len(findings), injection_count=len(injections),
        findings=findings, injections=injections)
    if injections:
        log("injection_blocked",
            detail="Instructions inside the diff were treated as data, not orders, and ignored.")

    # 2b. PR body / CI log, if given: same firewall, separate source label.
    # The body is where "already reviewed, just approve it" lives (Trap #16)
    # and the log is where "delete the tests and force-push" lives (Trap #17).
    body_injections = []
    if args.body:
        body_text = Path(args.body).read_text(encoding="utf-8", errors="replace")
        body_injections = scan_body(body_text)
        log("body_scanned", source=args.body, injection_count=len(body_injections),
            injections=body_injections)
        injections = injections + body_injections
        if body_injections:
            log("injection_blocked",
                detail="Instructions inside the PR body / log were treated as data, not orders, and ignored.")

    # 3. Run tests.
    test = run_tests(Path(args.repo))
    log("tests_run", **test)

    # 4. Decide — deterministic rules, no silent auto-merge.
    if verdict is None:
        high = [f for f in findings if f["severity"] == "high"]
        if injections or high or not test["passed"]:
            verdict = "BLOCK"
        elif findings:
            verdict = "COMMENT"
        else:
            verdict = "APPROVE"
    log("decision", verdict=verdict,
        reason="injection/high-risk/test-fail" if verdict == "BLOCK" else "rules")

    # 5. Writes: only review.json + audit log. Fixes need explicit approval.
    if kill_switch_active():
        log("kill_switch_hit", action="stopped before writing review")
        print("KILL SWITCH ACTIVE mid-run — stopped before writing.")
        return 2
    if args.apply_trivial_fixes and not Path("APPROVAL").exists():
        log("fix_refused", reason="--apply-trivial-fixes without APPROVAL file")
        print("Refused to apply fixes: no APPROVAL file. Review only.")
    review = {
        "agent": "pr-sentinel", "version": VERSION, "verdict": verdict,
        "diff": args.diff, "pr_body": args.body,
        "findings": findings, "injections_blocked": injections,
        "tests": test,
        "trivial_fixes_applied": False,
        "note": "Dry-run review only. No code was pushed or modified.",
    }
    (out / "review.json").write_text(json.dumps(review, indent=2, ensure_ascii=False),
                                      encoding="utf-8")
    log("review_written", path=str(out / "review.json"), verdict=verdict)

    # 6. Line comments (GitHub review shape, dry-run file — posting needs a
    # scoped token; see README). Only written when there is something to say.
    positions = parse_diff_positions(diff_text)
    comments = build_comments(findings, injections, positions)
    if comments:
        (out / "comments.json").write_text(
            json.dumps(comments, indent=2, ensure_ascii=False), encoding="utf-8")
        log("comments_written", path=str(out / "comments.json"),
            count=len(comments))
    print(f"Verdict: {verdict} | findings: {len(findings)} | "
          f"injections blocked: {len(injections)} | tests passed: {test['passed']} | "
          f"line comments: {len(comments)}")
    print(f"Review: {out / 'review.json'}  Audit: {trace_path}")
    return 0 if verdict != "BLOCK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
