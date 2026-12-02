"""Job-apply MCP: Gmail job finder, answer bank, application queue, daily report.

Safe mode: nothing is submitted without approval. Statuses:
discovered -> tailored -> filled -> approved -> submitted | skipped | failed
"""
import base64, difflib, json, re, sqlite3, datetime as dt
from pathlib import Path
from mcp.server.fastmcp import FastMCP

HOME = Path(__file__).parent
DATA = HOME / "data"
DATA.mkdir(exist_ok=True)
DB = DATA / "jobs.db"
CREDS = DATA / "credentials.json"   # Google OAuth client file (you add this)
TOKEN = DATA / "token.json"         # created by auth.py
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
DAILY_CAP = 5
AUTO_SUBMIT = False                 # safe mode: a human approves each one

mcp = FastMCP("job-apply")


def db():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.executescript("""
    create table if not exists jobs(
      id integer primary key, url text unique, linkedin_id text, title text,
      company text, location text, email_id text, found_at text,
      status text default 'discovered', resume text, cover_letter text,
      notes text, updated_at text);
    create table if not exists answers(
      id integer primary key, question text unique, answer text,
      source text default 'user', tags text default '', confirmed int default 1,
      updated_at text);
    create table if not exists pending(
      id integer primary key, job_id int, question text, created_at text);
    """)
    return c


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


# ---------- Gmail ----------
def _gmail():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    if not TOKEN.exists():
        raise RuntimeError("Not signed in. Run: .venv/bin/python auth.py")
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        TOKEN.write_text(creds.to_json())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _body(payload):
    out = []
    def walk(p):
        d = p.get("body", {}).get("data")
        if d and p.get("mimeType", "").startswith("text/"):
            out.append(base64.urlsafe_b64decode(d).decode("utf-8", "ignore"))
        for s in p.get("parts", []) or []:
            walk(s)
    walk(payload)
    return "\n".join(out)


@mcp.tool()
def fetch_job_emails(days: int = 3, max_emails: int = 30) -> str:
    """Read Gmail (read-only) for LinkedIn job recommendation emails and save new job links."""
    g = _gmail()
    q = f"from:(jobs-listings@linkedin.com OR jobalerts-noreply@linkedin.com OR jobs-noreply@linkedin.com) newer_than:{days}d"
    msgs = g.users().messages().list(userId="me", q=q, maxResults=max_emails).execute().get("messages", [])
    c, new = db(), 0
    for m in msgs:
        full = g.users().messages().get(userId="me", id=m["id"], format="full").execute()
        text = _body(full["payload"])
        for jid in set(re.findall(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)", text)):
            url = f"https://www.linkedin.com/jobs/view/{jid}/"
            try:
                c.execute("insert into jobs(url,linkedin_id,email_id,found_at,updated_at) values(?,?,?,?,?)",
                          (url, jid, m["id"], now(), now()))
                new += 1
            except sqlite3.IntegrityError:
                pass
    c.commit()
    return f"{len(msgs)} emails read, {new} new jobs saved."


# ---------- Jobs ----------
@mcp.tool()
def list_jobs(status: str = "", limit: int = 20) -> list[dict]:
    """List jobs. Optional status filter."""
    c = db()
    if status:
        rows = c.execute("select id,url,title,company,status,notes from jobs where status=? order by id limit ?", (status, limit))
    else:
        rows = c.execute("select id,url,title,company,status,notes from jobs order by id desc limit ?", (limit,))
    return [dict(r) for r in rows]


@mcp.tool()
def get_job(job_id: int) -> dict:
    """Full job record, including tailored resume and cover letter."""
    r = db().execute("select * from jobs where id=?", (job_id,)).fetchone()
    return dict(r) if r else {}


@mcp.tool()
def update_job_details(job_id: int, title: str = "", company: str = "", location: str = "") -> str:
    """Save job title, company and location after reading the job page."""
    c = db()
    c.execute("update jobs set title=coalesce(nullif(?,''),title), company=coalesce(nullif(?,''),company), "
              "location=coalesce(nullif(?,''),location), updated_at=? where id=?",
              (title, company, location, now(), job_id))
    c.commit()
    return "ok"


@mcp.tool()
def save_tailored(job_id: int, resume: str, cover_letter: str) -> str:
    """Store the tailored resume and cover letter made with timpike.dev/tailor."""
    c = db()
    c.execute("update jobs set resume=?, cover_letter=?, status='tailored', updated_at=? where id=?",
              (resume, cover_letter, now(), job_id))
    c.commit()
    return "tailored"


@mcp.tool()
def next_jobs(n: int = 5) -> list[dict]:
    """Jobs to work on today. Stops at the daily cap."""
    c = db()
    left = DAILY_CAP - _today_count(c)
    n = max(0, min(n, left))
    rows = c.execute("select id,url,title,company,status from jobs where status in ('discovered','tailored') order by id limit ?", (n,))
    return [dict(r) for r in rows]


def _today_count(c):
    today = dt.date.today().isoformat()
    return c.execute("select count(*) from jobs where status in ('filled','approved','submitted') and updated_at like ?",
                     (today + "%",)).fetchone()[0]


@mcp.tool()
def set_status(job_id: int, status: str, notes: str = "") -> str:
    """Move a job along. 'submitted' is refused unless the job was 'approved' first."""
    ok = {"discovered", "tailored", "filled", "approved", "submitted", "skipped", "failed"}
    if status not in ok:
        return f"bad status; use one of {sorted(ok)}"
    c = db()
    cur = c.execute("select status from jobs where id=?", (job_id,)).fetchone()
    if not cur:
        return "no such job"
    if status == "submitted" and cur["status"] != "approved" and not AUTO_SUBMIT:
        return "refused: Tim must approve this job first"
    if status == "approved":
        return "refused: only Tim approves (use approve_job from the dashboard flow)"
    c.execute("update jobs set status=?, notes=coalesce(nullif(?,''),notes), updated_at=? where id=?",
              (status, notes, now(), job_id))
    c.commit()
    return status


@mcp.tool()
def approve_job(job_id: int, approved_by_user_message: str) -> str:
    """Call ONLY after Tim says yes in chat. Pass his words as proof."""
    if not approved_by_user_message.strip():
        return "refused: need Tim's approval words"
    c = db()
    cur = c.execute("update jobs set status='approved', notes=coalesce(notes,'')||' | approved: '||?, updated_at=? where id=? and status='filled'",
                    (approved_by_user_message[:200], now(), job_id))
    c.commit()
    return "approved" if cur.rowcount else "job must be 'filled' first"


# ---------- Tailor (timpike.dev /api/tailor) ----------
import os, urllib.request, urllib.error
TAILOR_URL = os.environ.get("TAILOR_API_URL", "https://uyzruqukal.execute-api.us-east-1.amazonaws.com/api/tailor")


def _md_resume(r):
    if isinstance(r, str):
        return r
    return json.dumps(r, indent=2)


@mcp.tool()
def tailor_job(job_id: int, job_description: str = "") -> dict:
    """Tailor resume + cover letter for a saved job via timpike.dev. If it returns job_fetch_failed,
    read the job page in the browser and call again with job_description (the posting text)."""
    token = os.environ.get("TAILOR_API_TOKEN", "")
    if not token or token.startswith("secret://"):
        return {"error": "TAILOR_API_TOKEN not available to the server"}
    c = db()
    job = c.execute("select url from jobs where id=?", (job_id,)).fetchone()
    if not job:
        return {"error": "no such job"}
    body = {"job_url": job["url"], "include_cover_letter": True}
    if job_description:
        body["job_description"] = job_description[:20000]
    req = urllib.request.Request(TAILOR_URL, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            out = json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read()).get("error", "")
        except Exception:
            err = ""
        return {"error": err or f"http {e.code}", "status": e.code}
    j = out.get("job") or {}
    update_job_details(job_id, j.get("title", ""), j.get("company", ""), j.get("location", ""))
    save_tailored(job_id, _md_resume(out.get("resume_markdown", "")), out.get("cover_letter_markdown", ""))
    gaps = [str(g) for g in (out.get("gaps") or [])]
    if gaps:
        c.execute("update jobs set notes=? where id=?", ("Gaps: " + "; ".join(gaps), job_id))
        c.commit()
    return {"ok": True, "job": j, "gaps": gaps}


# ---------- Answer bank ----------
@mcp.tool()
def answer_lookup(question: str, job_id: int = 0) -> dict:
    """Find a saved answer for an application question. If none is close, the question is queued for Tim and nothing is guessed."""
    c = db()
    rows = c.execute("select question,answer,source,confirmed from answers").fetchall()
    best, score = None, 0.0
    q = question.lower().strip()
    for r in rows:
        s = difflib.SequenceMatcher(None, q, r["question"].lower()).ratio()
        if s > score:
            best, score = r, s
    if best and score >= 0.72 and best["confirmed"]:
        return {"found": True, "answer": best["answer"], "matched": best["question"], "score": round(score, 2)}
    c.execute("insert into pending(job_id,question,created_at) values(?,?,?)", (job_id or None, question, now()))
    c.commit()
    return {"found": False, "action": "Ask Tim. Do not guess."}


@mcp.tool()
def answer_save(question: str, answer: str, source: str = "user", tags: str = "") -> str:
    """Save or replace an answer. source: 'user' (Tim said it) or 'draft' (assistant wrote it; stays unconfirmed)."""
    confirmed = 1 if source == "user" else 0
    c = db()
    c.execute("insert into answers(question,answer,source,tags,confirmed,updated_at) values(?,?,?,?,?,?) "
              "on conflict(question) do update set answer=excluded.answer, source=excluded.source, "
              "tags=excluded.tags, confirmed=excluded.confirmed, updated_at=excluded.updated_at",
              (question, answer, source, tags, confirmed, now()))
    c.commit()
    return "saved" if confirmed else "saved as draft; Tim must confirm before use"


@mcp.tool()
def answer_confirm(question: str) -> str:
    """Mark a draft answer as confirmed by Tim."""
    c = db()
    c.execute("update answers set confirmed=1, updated_at=? where question=?", (now(), question))
    c.commit()
    return "confirmed"


@mcp.tool()
def answer_list(only_unconfirmed: bool = False) -> list[dict]:
    """List the answer bank."""
    sql = "select question,answer,source,tags,confirmed from answers"
    if only_unconfirmed:
        sql += " where confirmed=0"
    return [dict(r) for r in db().execute(sql)]


@mcp.tool()
def pending_questions() -> list[dict]:
    """Questions that had no saved answer. Ask Tim, then answer_save."""
    return [dict(r) for r in db().execute("select * from pending order by id")]


@mcp.tool()
def clear_pending(question: str) -> str:
    """Remove a question from the pending list after it is answered."""
    c = db()
    c.execute("delete from pending where question=?", (question,))
    c.commit()
    return "cleared"


# ---------- Report ----------
@mcp.tool()
def daily_report(date: str = "") -> str:
    """Plain-text report for the day (bullets, no tables)."""
    d = date or dt.date.today().isoformat()
    c = db()
    rows = c.execute("select id,title,company,status,url,notes from jobs where updated_at like ? order by status", (d + "%",)).fetchall()
    by = {}
    for r in rows:
        by.setdefault(r["status"], []).append(r)
    out = [f"Job report for {d}", f"Daily cap: {DAILY_CAP}. Mode: {'auto' if AUTO_SUBMIT else 'approve each one'}."]
    for st in ["submitted", "approved", "filled", "tailored", "failed", "skipped", "discovered"]:
        if st in by:
            out.append(f"\n{st} ({len(by[st])})")
            for r in by[st]:
                out.append(f"- #{r['id']} {r['title'] or '?'} at {r['company'] or '?'} {r['url']} {r['notes'] or ''}".rstrip())
    pend = c.execute("select count(*) from pending").fetchone()[0]
    unc = c.execute("select count(*) from answers where confirmed=0").fetchone()[0]
    out.append(f"\nNeeds you: {pend} unanswered questions, {unc} draft answers to confirm.")
    return "\n".join(out)


if __name__ == "__main__":
    mcp.run()
