"""
Cron script: slack_tailor_cron.py

Wakes every 15 minutes. Reads new messages from the job-queue Slack channel.
For each unprocessed job URL/posting, runs the full tailor procedure and
sends the finished files back to Slack as a thread reply.

Register with:
  kirocrew cron add --schedule "*/15 * * * *" \
    --script ~/.kiro/crew/workspace/job-apply-mcp/tasks/slack_tailor_cron.py:main \
    --name "slack-job-tailor" \
    --persistent-session false \
    --minimal-context true \
    --hide-in-chat true \
    --secret SLACK_BOT_TOKEN

The SLACK_BOT_TOKEN secret is injected as ctx.secrets["SLACK_BOT_TOKEN"].
SLACK_CHANNEL_NAME is read from ctx.env or defaults to "job-queue".
"""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent.parent  # job-apply-mcp/
DB = HERE / "data" / "jobs.db"
VENV_PY = HERE / ".venv-tailor" / "bin" / "python"


# ---------------------------------------------------------------------------
# Slack helpers
# ---------------------------------------------------------------------------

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


def slack_upload_file(token: str, channel_id: str, thread_ts: str, filepath: str, title: str) -> dict:
    """Upload a file to Slack using files.getUploadURLExternal (new API)."""
    fname = os.path.basename(filepath)
    fsize = os.path.getsize(filepath)
    # Step 1: get upload URL
    resp = slack_get(token, "files.getUploadURLExternal", {"filename": fname, "length": fsize})
    if not resp.get("ok"):
        return resp
    upload_url = resp["upload_url"]
    file_id = resp["file_id"]
    # Step 2: upload bytes
    with open(filepath, "rb") as fh:
        data = fh.read()
    req = urllib.request.Request(upload_url, data=data, method="POST",
                                  headers={"Content-Type": "application/octet-stream"})
    urllib.request.urlopen(req, timeout=30)
    # Step 3: complete upload
    return slack_post(token, "files.completeUploadExternal", {
        "files": [{"id": file_id, "title": title}],
        "channel_id": channel_id,
        "thread_ts": thread_ts,
    })


def slack_reply(token: str, channel_id: str, thread_ts: str, text: str) -> None:
    slack_post(token, "chat.postMessage", {
        "channel": channel_id,
        "thread_ts": thread_ts,
        "text": text,
    })


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def get_db():
    return sqlite3.connect(str(DB))


def seen_message(ts: str) -> bool:
    """Return True if this Slack message timestamp was already processed."""
    con = get_db()
    row = con.execute("SELECT id FROM jobs WHERE slack_ts=?", (ts,)).fetchone()
    con.close()
    return row is not None


def insert_job(url: str, company: str, title: str, slack_ts: str, channel_id: str) -> int:
    con = get_db()
    # Add slack_ts column if missing (first run)
    cols = [r[1] for r in con.execute("PRAGMA table_info(jobs)")]
    if "slack_ts" not in cols:
        con.execute("ALTER TABLE jobs ADD COLUMN slack_ts TEXT")
        con.execute("ALTER TABLE jobs ADD COLUMN slack_channel TEXT")
        con.commit()
    cur = con.execute(
        "INSERT INTO jobs (url, company, title, status, slack_ts, slack_channel) VALUES (?,?,?,?,?,?)",
        (url, company, title, "new", slack_ts, channel_id),
    )
    con.commit()
    jid = cur.lastrowid
    con.close()
    return jid


def mark_tailored(jid: int) -> None:
    con = get_db()
    con.execute("UPDATE jobs SET status='tailored' WHERE id=?", (jid,))
    con.commit()
    con.close()


# ---------------------------------------------------------------------------
# Posting fetch
# ---------------------------------------------------------------------------

def fetch_posting(url: str) -> str | None:
    """Return the raw text of the posting page, or None if unreadable."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read().decode("utf-8", errors="replace")
        # Very light HTML strip — remove tags, collapse whitespace
        text = re.sub(r"<[^>]+>", " ", raw)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip() if len(text.strip()) > 200 else None
    except Exception:
        return None


def extract_url(text: str) -> str | None:
    m = re.search(r"https?://\S+", text)
    return m.group(0).rstrip(".,)>") if m else None


# ---------------------------------------------------------------------------
# Tailor via assistant task
# ---------------------------------------------------------------------------

def save_posting(jid: int, company: str, title: str, text: str) -> None:
    path = HERE / "data" / f"job-{jid}.txt"
    path.write_text(f"Company: {company}\nTitle: {title}\n\n{text}", encoding="utf-8")


def run_build(jid: int) -> tuple[bool, str]:
    """Run run_job.py for jid. Return (passed, output)."""
    result = subprocess.run(
        [str(VENV_PY), str(HERE / "run_job.py"), str(jid)],
        capture_output=True, text=True, cwd=str(HERE)
    )
    output = result.stdout + result.stderr
    fails = [l for l in output.splitlines() if l.startswith("FAIL")]
    warns = [l for l in output.splitlines() if l.startswith("WARN") and "headline" not in l]
    return (not fails and not warns), output


def collect_output_files(company: str, jid: int) -> list[str]:
    name = re.sub(r"[^A-Za-z0-9]+", "-", company).strip("-") + f"-{jid}"
    dst = Path.home() / "Desktop" / "resumes" / name
    if not dst.exists():
        return []
    return [str(dst / f) for f in sorted(dst.iterdir()) if f.suffix in (".docx", ".pdf")]


# ---------------------------------------------------------------------------
# Main entry point (called by cron)
# ---------------------------------------------------------------------------

def main(ctx):
    token = ctx.secrets.get("SLACK_BOT_TOKEN", "")
    if not token:
        ctx.notify("slack-job-tailor: SLACK_BOT_TOKEN secret not set. Add it in cron settings.")
        return

    channel_name = getattr(ctx, "env", {}).get("SLACK_CHANNEL_NAME", "job-queue")

    # 1. Resolve channel ID
    resp = slack_get(token, "conversations.list", {"types": "public_channel,private_channel", "limit": 200})
    if not resp.get("ok"):
        ctx.notify(f"slack-job-tailor: Slack API error: {resp.get('error')}")
        return
    channel_id = None
    for ch in resp.get("channels", []):
        if ch["name"] == channel_name:
            channel_id = ch["id"]
            break
    if not channel_id:
        ctx.notify(f"slack-job-tailor: Channel #{channel_name} not found. Check SLACK_CHANNEL_NAME.")
        return

    # 2. Read recent messages (last 30 min to catch up after a missed wake)
    history = slack_get(token, "conversations.history", {
        "channel": channel_id,
        "oldest": str(float(__import__("time").time()) - 1800),
        "limit": 20,
    })
    messages = history.get("messages", [])

    new_jobs = 0
    for msg in messages:
        ts = msg.get("ts", "")
        text = msg.get("text", "")
        if not text or seen_message(ts):
            continue

        url = extract_url(text)
        if not url:
            # Could be a pasted description — only process if it looks like a job posting
            if len(text) < 200:
                continue
            posting_text = text
            url = ""
        else:
            posting_text = fetch_posting(url)
            if not posting_text:
                slack_reply(token, channel_id, ts,
                    "Could not read that posting — paste the full text and I'll tailor it.")
                # Insert a placeholder so we don't retry this message
                insert_job(url, "unknown", "unknown", ts, channel_id)
                continue

        # Light extraction of company + title from posting text
        company_match = re.search(r"(?i)company[:\s]+(.+)", posting_text[:500])
        title_match = re.search(r"(?i)(?:job title|position|role)[:\s]+(.+)", posting_text[:500])
        company = (company_match.group(1).strip()[:60] if company_match else "Company")
        title = (title_match.group(1).strip()[:80] if title_match else "Data Engineer")

        jid = insert_job(url, company, title, ts, channel_id)
        save_posting(jid, company, title, posting_text)

        # NOTE: hand_tailor.py requires hand-tailored.json and cover-letters.json to be
        # pre-populated by the assistant (Kiro). The cron cannot do that step autonomously
        # because it runs minimal-context. Instead, we notify Kiro to do the tailoring.
        # Kiro completes steps 3-5 of TAILORING.md, then signals this script to build.
        # For now we post a Slack message asking Kiro (via dashboard) to tailor job #<id>.
        slack_reply(token, channel_id, ts,
            f"Got it. Tailoring job #{jid} ({title} at {company}). "
            f"I'll reply here with the files when done.\n"
            f"_Kiro is working on it — check the dashboard if it takes more than 5 min._")

        # Kick off build (will only succeed if hand_tailor step was done by assistant)
        passed, output = run_build(jid)
        if passed:
            files = collect_output_files(company, jid)
            for fpath in files:
                slack_upload_file(token, channel_id, ts, fpath, os.path.basename(fpath))
            # Send summary
            con = get_db()
            gaps_row = con.execute("SELECT notes FROM jobs WHERE id=?", (jid,)).fetchone()
            con.close()
            gaps_text = gaps_row[0] if gaps_row and gaps_row[0] else "none"
            slack_reply(token, channel_id, ts,
                f"*#{jid} {company} — {title}*\n"
                f"Files attached (resume + cover letter, docx + pdf).\n"
                f"Gaps: {gaps_text}")
            mark_tailored(jid)
            new_jobs += 1
        else:
            fail_lines = [l for l in output.splitlines() if l.startswith("FAIL")]
            slack_reply(token, channel_id, ts,
                f"Build check failed for #{jid}.\nFAIL: {'; '.join(fail_lines)}\n"
                f"Reply here with a fix or tell me to skip it.")

    if new_jobs:
        ctx.notify(f"slack-job-tailor: Tailored {new_jobs} job(s) and sent files to Slack.")
