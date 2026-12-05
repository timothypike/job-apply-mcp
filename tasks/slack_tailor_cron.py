"""
Cron script: slack_tailor_cron.py  (Phase 1 — Slack intake only)

Wakes every 15 minutes. Reads new messages from #job-queue.
For each new job link OR pasted job description:
  1. If the message contains a URL, fetches the posting from that URL.
     If not, and the message is 200+ chars, treats the message body as the posting.
  2. Saves it to data/job-<id>.txt and records the job in jobs.db with status='pending'.
  3. Replies in the Slack thread: "Got it, tailoring…"
  4. Writes a handoff file: data/slack-pending-<id>.json

Phase 2 (the AI tailoring) is done by the agent cron 'slack-tailor-agent'.
It reads pending handoff files, runs the full TAILORING.md procedure, then
uploads the finished files to Slack and marks the job 'tailored'.

Token setup (one-time):
  echo "xoxb-your-token-here" > ~/.kiro/crew/crons/slack_token.txt
  chmod 600 ~/.kiro/crew/crons/slack_token.txt

SLACK_CHANNEL_NAME is read from ctx.message or defaults to "job-queue".
"""

import json
import os
import re
import sqlite3
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path.home() / ".kiro" / "crew" / "workspace" / "job-apply-mcp"
DB = HERE / "data" / "jobs.db"
TOKEN_FILE = Path(__file__).parent / "slack_token.txt"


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


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def get_db():
    return sqlite3.connect(str(DB))


def _ensure_slack_columns() -> None:
    con = get_db()
    cols = [r[1] for r in con.execute("PRAGMA table_info(jobs)")]
    if "slack_ts" not in cols:
        con.execute("ALTER TABLE jobs ADD COLUMN slack_ts TEXT")
        con.execute("ALTER TABLE jobs ADD COLUMN slack_channel TEXT")
        con.commit()
    con.close()


def seen_message(ts: str) -> bool:
    _ensure_slack_columns()
    con = get_db()
    # Only treat as seen if the job was actually processed (not skipped/discovered)
    row = con.execute(
        "SELECT id FROM jobs WHERE slack_ts=? AND status NOT IN ('skipped','discovered')",
        (ts,)
    ).fetchone()
    con.close()
    return row is not None


def insert_job(url: str, company: str, title: str, slack_ts: str, channel_id: str) -> int:
    """Insert a new job. url may be empty for pasted descriptions; use slack_ts as dedup key."""
    _ensure_slack_columns()
    con = get_db()

    # For pasted descriptions (no URL), use a synthetic unique URL based on ts
    effective_url = url if url else f"slack://{channel_id}/{slack_ts}"

    cur = con.execute(
        "INSERT OR IGNORE INTO jobs (url, company, title, status, slack_ts, slack_channel) VALUES (?,?,?,?,?,?)",
        (effective_url, company, title, "pending", slack_ts, channel_id),
    )
    con.commit()
    jid = cur.lastrowid
    if not jid:
        # URL already exists; return its id
        row = con.execute("SELECT id FROM jobs WHERE url=?", (effective_url,)).fetchone()
        jid = row[0] if row else None
        if jid:
            con.execute(
                "UPDATE jobs SET slack_ts=?, slack_channel=? WHERE id=? AND slack_ts IS NULL",
                (slack_ts, channel_id, jid),
            )
            con.commit()
    con.close()
    return jid


# ---------------------------------------------------------------------------
# Posting fetch
# ---------------------------------------------------------------------------

def fetch_posting(url: str):
    # SmartRecruiters: use their public JSON API
    sr = re.match(r"https://jobs\.smartrecruiters\.com/([^/]+)/(\d+)", url)
    if sr:
        try:
            company_slug, job_id = sr.group(1), sr.group(2)
            api = f"https://api.smartrecruiters.com/v1/companies/{company_slug}/postings/{job_id}"
            req = urllib.request.Request(api, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read())
            sections = data.get("jobAd", {}).get("sections", {})
            parts = [
                f"Title: {data.get('name', '')}",
                f"Company: {data.get('company', {}).get('name', '')}",
                f"Location: {data.get('location', {}).get('city', '')}",
            ]
            for key in ("jobDescription", "qualifications", "additionalInformation"):
                html = sections.get(key, {}).get("text", "")
                if html:
                    text = re.sub(r"<[^>]+>", " ", html)
                    text = re.sub(r"[ \t]+", " ", text).strip()
                    parts.append(text)
            result = "\n\n".join(p for p in parts if p)
            return result if len(result) > 200 else None
        except Exception:
            pass

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read().decode("utf-8", errors="replace")
        text = re.sub(r"<[^>]+>", " ", raw)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip() if len(text.strip()) > 200 else None
    except Exception:
        return None


def extract_url(text: str):
    # Slack wraps links as <url|display> -- strip the display part first
    text = re.sub(r"<(https?://[^|>]+)\|[^>]*>", r"\1", text)
    text = re.sub(r"<(https?://[^>]+)>", r"\1", text)
    m = re.search(r"https?://\S+", text)
    return m.group(0).rstrip(".,)>") if m else None


# ---------------------------------------------------------------------------
# Main entry point (Phase 1: intake only)
# ---------------------------------------------------------------------------

def _intake_main(ctx):
    token = _load_token()
    if not token:
        ctx.notify(
            "slack-job-tailor: No token found. "
            "Run: echo 'xoxb-...' > ~/.kiro/crew/crons/slack_token.txt"
        )
        return

    channel_name = (ctx.message or "").strip() or "job-queue"

    resp = slack_get(token, "conversations.list", {"types": "public_channel", "limit": 200})
    if not resp.get("ok"):
        ctx.notify(f"slack-job-tailor: Slack API error: {resp.get('error')}")
        return

    channel_id = next(
        (ch["id"] for ch in resp.get("channels", []) if ch["name"] == channel_name),
        None,
    )
    if not channel_id:
        ctx.notify(f"slack-job-tailor: Channel #{channel_name} not found.")
        return

    import time
    # Use the most recent processed slack_ts from jobs.db as the oldest boundary,
    # falling back to 24 hours if the db is empty. This ensures messages posted
    # while the cron was down (laptop closed, EC2 restart) are not missed.
    try:
        con = get_db()
        row = con.execute(
            "SELECT MAX(CAST(slack_ts AS REAL)) FROM jobs "
            "WHERE slack_ts IS NOT NULL AND status NOT IN ('skipped','discovered')"
        ).fetchone()
        con.close()
        last_ts = row[0] if row and row[0] else 0
        oldest = str(last_ts + 0.000001) if last_ts else str(float(time.time()) - 86400)
    except Exception:
        oldest = str(float(time.time()) - 86400)

    history = slack_get(token, "conversations.history", {
        "channel": channel_id,
        "oldest": oldest,
        "limit": 50,
    })

    queued = 0
    errors = []
    for msg in history.get("messages", []):
        ts = msg.get("ts", "")
        text = msg.get("text", "")
        if not text or seen_message(ts):
            continue
        if msg.get("bot_id") or msg.get("subtype") == "bot_message":
            continue

        # A pasted job description often carries links copied with it (company
        # page, apply link). If the message has real text beyond its links,
        # treat the message itself as the posting and keep only a job link.
        plain = re.sub(r"<https?://[^|>]+\|([^>]*)>", r"\1", text)
        plain = re.sub(r"<https?://[^>]+>", "", plain).strip()
        url = extract_url(text)
        if len(plain) >= 500:
            posting_text = plain
            links = re.findall(r"<(https?://[^|>]+)", text)
            job_links = [u for u in links if re.search(r"/jobs?/(view/)?\d|greenhouse|lever\.co|workday|ashby", u)]
            url = re.sub(r"[?#].*$", "", job_links[0]).replace("&amp;", "&") if job_links else ""
        elif url:
            # URL mode: fetch the posting from the web
            posting_text = fetch_posting(url)
            if not posting_text:
                slack_reply(token, channel_id, ts,
                    "Could not read that posting — paste the full job description as a reply in this thread and I'll tailor it.")
                # Mark as seen so we don't retry forever
                insert_job(url, "unknown", "unknown", ts, channel_id)
                continue
        else:
            # Pasted description mode: message body IS the posting
            if len(text.strip()) < 200:
                # Too short to be a job posting; skip silently
                continue
            posting_text = text
            url = ""  # will be stored as slack://<channel>/<ts> by insert_job

        # Extract company/title from posting header lines
        company_match = re.search(r"(?i)^company:\s*(.+)", posting_text, re.MULTILINE)
        title_match = re.search(r"(?i)^title:\s*(.+)", posting_text, re.MULTILINE)
        company = (company_match.group(1).strip()[:60] if company_match else "Company")
        title = (title_match.group(1).strip()[:80] if title_match else "Data Engineer")

        jid = insert_job(url, company, title, ts, channel_id)
        if not jid:
            errors.append(f"insert_job returned None for ts={ts}")
            continue

        # Save posting text
        posting_path = HERE / "data" / f"job-{jid}.txt"
        posting_path.write_text(
            f"Company: {company}\nTitle: {title}\n\n{posting_text}", encoding="utf-8"
        )

        # Write handoff file for the agent cron
        handoff_path = HERE / "data" / f"slack-pending-{jid}.json"
        handoff_path.write_text(json.dumps({
            "jid": jid,
            "url": url,
            "company": company,
            "title": title,
            "channel_id": channel_id,
            "thread_ts": ts,
        }, indent=2), encoding="utf-8")

        slack_reply(token, channel_id, ts, "Got it — files coming in a moment.")
        queued += 1

    # --- Thread-reply scan: pick up pasted descriptions for JS-blocked URLs ---
    # When the bot asked "paste the full text", the user replies in the thread.
    # conversations.history only returns top-level messages, so we scan threads
    # for jobs whose posting file is still unknown (company == "unknown").
    con = get_db()
    waiting = con.execute(
        "SELECT id, slack_ts, slack_channel FROM jobs WHERE company='unknown' AND status='pending'"
    ).fetchall()
    con.close()

    for jid, orig_ts, orig_channel in waiting:
        if not orig_ts:
            continue
        # Skip if picks already exist — this job is already in progress
        hf = HERE / "data" / f"slack-pending-{jid}.json"
        if hf.exists():
            try:
                d = json.loads(hf.read_text())
                if d.get("phase") in ("picked", "tailored"):
                    continue
            except Exception:
                pass
        # Skip if posting file already has content (previous reply was processed)
        posting_file = HERE / "data" / f"job-{jid}.txt"
        if posting_file.exists() and posting_file.stat().st_size > 200:
            continue
        replies = slack_get(token, "conversations.replies", {
            "channel": orig_channel or channel_id,
            "ts": orig_ts,
            "limit": 20,
        })
        for reply in replies.get("messages", []):
            reply_ts = reply.get("ts", "")
            reply_text = reply.get("text", "").strip()
            # Skip the original message and bot messages
            if reply_ts == orig_ts:
                continue
            if reply.get("bot_id"):
                continue
            if len(reply_text) < 200:
                continue
            # This looks like a pasted description
            company_match = re.search(r"(?i)^company:\s*(.+)", reply_text, re.MULTILINE)
            title_match = re.search(r"(?i)^(?:title|job title|position|role):\s*(.+)", reply_text, re.MULTILINE)
            # Also try to extract from first lines if no explicit labels
            if not company_match:
                company_match = re.search(r"(?i)\bat\s+([A-Z][A-Za-z0-9 &,.-]{2,40})", reply_text[:300])
            company = (company_match.group(1).strip()[:60] if company_match else "Company")
            title_raw = title_match.group(1).strip()[:80] if title_match else "Data Engineer"

            # Update the job row with real company/title
            con = get_db()
            con.execute(
                "UPDATE jobs SET company=?, title=?, status='pending' WHERE id=?",
                (company, title_raw, jid),
            )
            con.commit()
            con.close()

            # Write/overwrite the posting file
            posting_path = HERE / "data" / f"job-{jid}.txt"
            posting_path.write_text(
                f"Company: {company}\nTitle: {title_raw}\n\n{reply_text}", encoding="utf-8"
            )

            # Write/overwrite the handoff file (no phase = needs picks)
            handoff_path = HERE / "data" / f"slack-pending-{jid}.json"
            handoff_path.write_text(json.dumps({
                "jid": jid,
                "url": "",
                "company": company,
                "title": title_raw,
                "channel_id": orig_channel or channel_id,
                "thread_ts": orig_ts,
            }, indent=2), encoding="utf-8")

            slack_reply(token, orig_channel or channel_id, orig_ts,
                "Got it — files coming in a moment.")
            queued += 1
            break  # only process first valid reply per job

    if queued:
        ctx.notify(f"slack-job-tailor: Queued {queued} job(s) for tailoring.")
    if errors:
        ctx.notify(f"slack-job-tailor: {len(errors)} error(s): {'; '.join(errors[:3])}")
    if not queued and not errors:
        ctx.notify("slack-job-tailor: Woke, checked #job-queue, nothing new to process.")


# ---------------------------------------------------------------------------
# Dispatcher + watchdog: starts Phase 2 / Phase 3 right away instead of waiting
# for their schedules, and resumes Phase 2 if it paused itself.
# ---------------------------------------------------------------------------
import subprocess, time
KC = str(Path.home() / ".kiro" / "crew-venv" / "bin" / "kirocrew")
PHASE2 = "774f530c"
PHASE3 = "a348db02"
WD_STATE = Path(__file__).parent / ".watchdog_state"


def _kc(*args):
    try:
        r = subprocess.run([KC, *args], capture_output=True, text=True, timeout=60)
        return (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return f"error: {e}"


def _watchdog(ctx):
    """Resume Phase 2 only when it paused itself after repeated failures.
    A pause Tim made on purpose (user_paused) is left alone."""
    try:
        d = json.loads((Path.home() / ".kiro" / "crew" / "crons.json").read_text())
        jobs = d if isinstance(d, list) else d.get("jobs", list(d.values()))
        job = next(j for j in jobs if isinstance(j, dict) and j.get("id") == PHASE2)
    except Exception:
        return False
    if not job.get("auto_paused") or job.get("user_paused"):
        return False
    last = 0.0
    try:
        last = float(WD_STATE.read_text())
    except Exception:
        pass
    if time.time() - last < 1800:
        return False  # resumed recently; do not loop on a hard failure
    WD_STATE.write_text(str(time.time()))
    _kc("cron", "resume", PHASE2)
    ctx.notify(f"slack-job-tailor: Phase 2 cron {PHASE2} paused itself. Resumed it.")
    return True


def _dispatch(ctx):
    data = HERE / "data"
    need_picks = need_build = False
    for hf in data.glob("slack-pending-*.json"):
        try:
            h = json.loads(hf.read_text())
        except Exception:
            continue
        jid = h.get("jid")
        phase = h.get("phase", "")
        if phase == "picked":
            need_build = True
        elif phase in ("", None) and (data / f"job-{jid}.txt").exists():
            need_picks = True
        elif phase == "failed":
            note = h.get("check_output") or ""
            if note.startswith("NO POSTING"):
                # Nothing to tailor: tell Tim once, close the job so a repost works
                try:
                    slack_reply(_load_token(), h["channel_id"], h["thread_ts"],
                        "I couldn't find a job description here. Post the job link or paste the full description as a new message.")
                except Exception:
                    pass
                c = sqlite3.connect(str(DB))
                c.execute("UPDATE jobs SET status='skipped' WHERE id=?", (jid,))
                c.commit(); c.close()
                hf.unlink(missing_ok=True)
                continue
            tries = h.get("dispatch_retries", 0)
            if tries < 3:
                h["dispatch_retries"] = tries + 1
                hf.write_text(json.dumps(h, indent=2))
                need_picks = True   # Phase 2 re-reads check_output and fixes the picks
    if need_picks or need_build:
        _watchdog(ctx)
    if need_picks:
        _kc("cron", "trigger", PHASE2)   # 409 while running is fine
    if need_build:
        _kc("cron", "trigger", PHASE3)


def main(ctx):
    try:
        _intake_main(ctx)
    finally:
        try:
            _dispatch(ctx)
        except Exception as e:
            ctx.notify(f"slack-job-tailor: dispatch error: {e}")
