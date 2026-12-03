"""
Cron script: slack_build_upload.py  (Phase 3 — build + upload)

Wakes every 5 minutes. Looks for handoff files with "phase": "picked"
in /Users/timpike/.kiro/crew/workspace/job-apply-mcp/data/.

For each such file:
  1. Runs run_job.py <id> (hand_tailor → build_pdf → screen_check).
  2. If it passes, uploads the 4 output files to Slack thread.
  3. Marks the job 'tailored' in jobs.db and removes the handoff file.
  4. If it fails, posts the FAIL/WARN output to Slack thread and leaves the
     handoff in place (so the agent cron can fix and re-pick if needed).

Token setup: ~/.kiro/crew/crons/slack_token.txt (chmod 600)
"""

import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path.home() / ".kiro" / "crew" / "workspace" / "job-apply-mcp"
DB = HERE / "data" / "jobs.db"
TOKEN_FILE = Path(__file__).parent / "slack_token.txt"
VENV_PY = HERE / ".venv-tailor" / "bin" / "python"


# ---------------------------------------------------------------------------
# Slack helpers
# ---------------------------------------------------------------------------

def _load_token() -> str:
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text().strip()
    return ""


def slack_get(token: str, method: str, params: dict) -> dict:
    url = f"https://slack.com/api/{method}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def slack_post(token: str, method: str, payload: dict) -> dict:
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"https://slack.com/api/{method}",
        data=data,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def slack_reply(token: str, channel_id: str, thread_ts: str, text: str) -> None:
    slack_post(token, "chat.postMessage", {
        "channel": channel_id,
        "thread_ts": thread_ts,
        "text": text,
    })


def slack_upload_file(token: str, channel_id: str, thread_ts: str, filepath: str, title: str) -> dict:
    """Upload a file to Slack using the v2 external upload API."""
    fname = os.path.basename(filepath)
    fsize = os.path.getsize(filepath)
    resp = slack_get(token, "files.getUploadURLExternal", {"filename": fname, "length": fsize})
    if not resp.get("ok"):
        return resp
    upload_url = resp["upload_url"]
    file_id = resp["file_id"]
    with open(filepath, "rb") as fh:
        data = fh.read()
    req = urllib.request.Request(upload_url, data=data, method="POST",
                                  headers={"Content-Type": "application/octet-stream"})
    urllib.request.urlopen(req, timeout=30)
    return slack_post(token, "files.completeUploadExternal", {
        "files": [{"id": file_id, "title": title}],
        "channel_id": channel_id,
        "thread_ts": thread_ts,
    })


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def mark_tailored(jid: int) -> None:
    con = sqlite3.connect(str(DB))
    con.execute("UPDATE jobs SET status='tailored' WHERE id=?", (jid,))
    con.commit()
    con.close()


def get_company(jid: int) -> str:
    con = sqlite3.connect(str(DB))
    row = con.execute("SELECT company FROM jobs WHERE id=?", (jid,)).fetchone()
    con.close()
    return row[0] if row else "unknown"


# ---------------------------------------------------------------------------
# Build helpers
# ---------------------------------------------------------------------------

def run_build(jid: int):
    """Run run_job.py if hand-tailored.json exists, else build_docs+build_pdf directly (Bedrock path)."""
    ht_path = HERE / "data" / "hand-tailored.json"
    if ht_path.exists():
        try:
            import json as _j
            picks = _j.load(open(str(ht_path)))
            if str(jid) in picks:
                # Normal hand-tailor path
                result = subprocess.run(
                    [str(VENV_PY), str(HERE / "run_job.py"), str(jid)],
                    capture_output=True, text=True, cwd=str(HERE),
                )
                output = result.stdout + result.stderr
                lines = output.splitlines()
                fails = [l for l in lines if l.startswith("FAIL")]
                return (not fails), output
        except Exception:
            pass

    # Bedrock path: resume already in jobs.db, cover letter in cover-letters.json
    # Build docx and pdf directly, then run screen_check
    out_lines = []
    for script, args in [
        ("build_docs.py", [str(jid)]),
        ("build_pdf.py", [str(jid)]),
    ]:
        r = subprocess.run(
            [str(VENV_PY), str(HERE / script)] + args,
            capture_output=True, text=True, cwd=str(HERE),
        )
        out_lines.append(r.stdout + r.stderr)
        if r.returncode != 0:
            return False, "\n".join(out_lines)

    # Run screen_check
    posting = HERE / "data" / f"job-{jid}.txt"
    r = subprocess.run(
        [str(VENV_PY), str(HERE / "screen_check.py"), str(jid), str(posting)],
        capture_output=True, text=True, cwd=str(HERE),
    )
    output = "\n".join(out_lines) + "\n" + r.stdout + r.stderr
    lines = output.splitlines()
    fails = [l for l in lines if l.startswith("FAIL")]
    fails = [l for l in lines if l.startswith("FAIL")]
    return (not fails), output


def find_output_files(jid: int) -> list:
    """Find output files — check applications/ first, then Desktop/resumes/ as fallback."""
    company = get_company(jid)
    name = re.sub(r"[^A-Za-z0-9]+", "-", company).strip("-") + f"-{jid}"
    # Primary: applications dir (always written, even on EC2)
    src = HERE / "applications" / name
    if src.exists():
        files = [str(f) for f in sorted(src.iterdir()) if f.suffix in (".docx", ".pdf")]
        if files:
            return files
    # Fallback: Desktop/resumes (Mac only)
    dst = Path.home() / "Desktop" / "resumes" / name
    if dst.exists():
        return [str(f) for f in sorted(dst.iterdir()) if f.suffix in (".docx", ".pdf")]
    return []


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(ctx):
    token = _load_token()
    if not token:
        ctx.notify("slack-build-upload: No token. Set ~/.kiro/crew/crons/slack_token.txt")
        return

    data_dir = HERE / "data"
    handoff_files = sorted(data_dir.glob("slack-pending-*.json"))
    if not handoff_files:
        return  # nothing to do

    built = 0
    for hf in handoff_files:
        try:
            handoff = json.loads(hf.read_text())
        except Exception:
            continue

        if handoff.get("phase") != "picked":
            continue  # agent cron hasn't finished picks yet

        jid = handoff["jid"]
        channel_id = handoff["channel_id"]
        thread_ts = handoff["thread_ts"]

        slack_reply(token, channel_id, thread_ts, f"Building files for job #{jid}…")

        passed, output = run_build(jid)

        if not passed:
            # Post the check output so the agent cron can fix it
            snippet = "\n".join(output.splitlines()[:30])
            slack_reply(token, channel_id, thread_ts,
                f"⚠️ Job #{jid} has check failures — fix needed:\n```\n{snippet}\n```")
            # Mark phase=failed so the agent cron retries picks
            handoff["phase"] = "failed"
            handoff["check_output"] = output[:2000]
            hf.write_text(json.dumps(handoff, indent=2))
            ctx.notify(f"slack-build-upload: job #{jid} FAILED checks — see Slack thread.")
            continue

        output_files = find_output_files(jid)
        if not output_files:
            slack_reply(token, channel_id, thread_ts,
                f"⚠️ Job #{jid} built but no output files found in ~/Desktop/resumes.")
            continue

        for fpath in output_files:
            slack_upload_file(token, channel_id, thread_ts,
                              fpath, os.path.basename(fpath))

        slack_reply(token, channel_id, thread_ts,
            f"✅ Job #{jid} done — {len(output_files)} files uploaded above.")

        mark_tailored(jid)
        hf.unlink()
        built += 1

    if built:
        ctx.notify(f"slack-build-upload: uploaded files for {built} job(s).")
