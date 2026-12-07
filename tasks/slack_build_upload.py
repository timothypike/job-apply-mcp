"""
Cron script: slack_build_upload.py  (Phase 3 — build + upload)

Wakes every 5 minutes. Looks for handoff files with "phase": "picked"
in ~/.kiro/crew/workspace/job-apply-mcp/data/.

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
            picks = json.load(open(str(ht_path)))
        except Exception as e:
            return False, f"FAIL: could not parse hand-tailored.json: {e}"
        if str(jid) in picks:
            result = subprocess.run(
                [str(VENV_PY), str(HERE / "run_job.py"), str(jid)],
                capture_output=True, text=True, cwd=str(HERE),
            )
            output = result.stdout + result.stderr
            fails = [l for l in output.splitlines() if l.startswith("FAIL")]
            if result.returncode != 0 and not fails:
                # run_job crashed (e.g. hand_tailor.py exited) before any check ran
                err = _crash_reason(jid)
                output += f"\nFAIL: build crashed: {err}"
                fails = [err]
            return (not fails), output

    return False, f"FAIL: no picks found in hand-tailored.json for job #{jid}"


def _crash_reason(jid: int) -> str:
    r = subprocess.run([str(VENV_PY), str(HERE / "hand_tailor.py"), str(jid)],
                       capture_output=True, text=True, cwd=str(HERE))
    lines = [l for l in (r.stderr + r.stdout).splitlines()
             if l.strip() and "Warning" not in l and "warnings.warn" not in l]
    return lines[-1] if lines else "unknown error"


def _repair_missing_roles(jid: int, output: str) -> bool:
    """Every role needs at least one bullet. Fill a skipped role with the
    bullet used for that role in the most recent other job, else bullet 0."""
    m = re.search(r"no bullets chosen for role (.+)", output)
    if not m:
        return False
    ht_path = HERE / "data" / "hand-tailored.json"
    picks = json.loads(ht_path.read_text())
    sel = picks.get(str(jid))
    if not sel:
        return False
    src = json.loads((HERE / "tailor_cache" / "resume-data.json").read_text())
    others = [v for k, v in picks.items() if k not in ("_note", str(jid)) and isinstance(v, dict)]
    changed = False
    for job in src["experience"]:
        role = job["role"]
        if sel["bullets"].get(role):
            continue
        idx = [0]
        for o in reversed(others):
            b = (o.get("bullets") or {}).get(role)
            if b and all(i < len(job["bullets"]) for i in b):
                idx = b[:1]
                break
        sel["bullets"][role] = idx
        changed = True
    if changed:
        ht_path.write_text(json.dumps(picks, indent=2))
    return changed


def _gap_summary(jid: int) -> str:
    """List the gaps for Tim: REQUIRED flags first, then other flags, then bridges."""
    try:
        sel = json.loads((HERE / "data" / "hand-tailored.json").read_text()).get(str(jid), {})
        gaps = sel.get("gaps", {})
    except Exception:
        return ""
    if not isinstance(gaps, dict) or not gaps:
        return ""
    req, other, bridged = [], [], []
    for term, g in gaps.items():
        if not isinstance(g, dict):
            continue
        if g.get("bridge"):
            bridged.append(f"{term} (bridged to {g['bridge']})")
        elif "REQUIRED" in (g.get("note") or "").upper():
            req.append(term)
        else:
            other.append(term)
    lines = []
    if req:
        lines.append("Required gaps to check: " + ", ".join(req))
    if other:
        lines.append("Other gaps (not claimed): " + ", ".join(other))
    if bridged:
        lines.append("Bridged in the letter: " + ", ".join(bridged))
    return ("\n" + "\n".join(lines)) if lines else ""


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


def _repair_bridge_fails(jid: int, output: str) -> bool:
    """
    Auto-fix 'bridged gap not in letter' FAILs by appending the missing
    bridge sentences to the cover letter. Returns True if anything was fixed.
    """
    import re as _re
    fail_lines = [l for l in output.splitlines() if l.startswith("FAIL") and "bridge" in l.lower()]
    if not fail_lines:
        return False

    ht_path = HERE / "data" / "hand-tailored.json"
    cl_path = HERE / "data" / "cover-letters.json"
    if not ht_path.exists() or not cl_path.exists():
        return False

    picks = json.loads(ht_path.read_text()).get(str(jid), {})
    gaps = picks.get("gaps", {})
    if not isinstance(gaps, dict):
        return False  # gaps is a flat list (old Bedrock format) — nothing to repair
    letters = json.loads(cl_path.read_text())
    letter = letters.get(str(jid), "")
    if not letter:
        return False

    # Collect bridge terms that are missing from the letter
    missing_bridges = []
    for term, g in gaps.items():
        if not isinstance(g, dict) or not g.get("bridge"):
            continue
        bridge_skill = g["bridge"]
        # Check if the term AND bridge skill both appear in the same sentence
        sents = _re.split(r"(?<=[.!?])\s+", letter)
        def _word_in(t, s):
            return bool(_re.search(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % _re.escape(t), s, _re.I))
        already_bridged = any(_word_in(term, s) and _word_in(bridge_skill, s) for s in sents)
        if not already_bridged:
            missing_bridges.append((term, bridge_skill))

    if not missing_bridges:
        return False

    # Build bridge sentences using TAILORING.md style: honest, one sentence each
    BRIDGE_TEMPLATES = {
        "Snowflake": "Snowflake would be new to me, and my warehouse SQL work has been in Amazon Redshift, which carries straight over.",
        "BigQuery": "BigQuery would be new to me, and my experience with Athena and Amazon Redshift covers the same column-store querying pattern.",
        "Databricks": "Databricks would be new to me, and Spark on EMR is my comparable distributed compute platform.",
        "Airflow": "Airflow would be new to me, and AWS Step Functions is my orchestration tool today.",
        "Dagster": "Dagster would be new to me, and AWS Step Functions is my orchestration tool today.",
        "Prefect": "Prefect would be new to me, and AWS Step Functions is my orchestration tool today.",
        "Azure Data Factory": "Azure Data Factory would be new to me, and AWS Glue is my comparable ETL service.",
        "SSIS": "SSIS would be new to me, and AWS Glue is my comparable ETL service.",
        "Fivetran": "Fivetran would be new to me, and AWS Glue covers the ingestion and catalog work I do.",
        "dbt": "dbt would be new to me, and I have done similar transformation work with SQL and Python in Redshift.",
    }

    bridge_lines = []
    for term, bridge_skill in missing_bridges:
        sentence = BRIDGE_TEMPLATES.get(term)
        if not sentence:
            # Generic template
            sentence = f"{term} would be new to me, and my experience with {bridge_skill} covers the comparable work."
        bridge_lines.append(sentence)

    # Insert bridge paragraph before the closing paragraph
    # Closing paragraph starts with "More about my work"
    close_marker = "More about my work"
    if close_marker in letter:
        idx = letter.index(close_marker)
        # Find the start of that paragraph (after the preceding \n\n)
        insert_at = letter.rfind("\n\n", 0, idx) + 2
        bridge_para = " ".join(bridge_lines)
        letter = letter[:insert_at] + bridge_para + "\n\n" + letter[insert_at:]
    else:
        # Insert before Tim's existing close; never add a second close
        bridge_para = " ".join(bridge_lines)
        for marker in ("I look forward to hearing from you", "Best,"):
            if marker in letter:
                idx = letter.index(marker)
                insert_at = letter.rfind("\n\n", 0, idx)
                insert_at = 0 if insert_at < 0 else insert_at + 2
                letter = letter[:insert_at] + bridge_para + "\n\n" + letter[insert_at:]
                break
        else:
            return False  # no close found; leave the letter alone

    letters[str(jid)] = letter
    cl_path.write_text(json.dumps(letters, indent=2))
    return True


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

    import time as _time
    now = _time.time()
    built = 0
    for hf in handoff_files:
        try:
            handoff = json.loads(hf.read_text())
        except Exception:
            hf.unlink(missing_ok=True)
            continue

        jid = handoff.get("jid")
        if not jid:
            hf.unlink(missing_ok=True)
            continue

        channel_id = handoff["channel_id"]
        thread_ts = handoff["thread_ts"]

        # --- Reconcile stuck jobs ---
        phase = handoff.get("phase", "")
        hf_age_mins = (now - hf.stat().st_mtime) / 60

        # Case 1: permanently failed (3+ retries) — clean up and notify
        if phase == "failed" and handoff.get("auto_retries", 0) >= 3:
            ctx.notify(f"slack-build-upload: job #{jid} gave up after 3 retries. Removing.")
            hf.unlink(missing_ok=True)
            continue

        # Case 2: no posting file — intake wrote handoff but never saved the txt
        posting_file = HERE / "data" / f"job-{jid}.txt"
        if not posting_file.exists() and hf_age_mins > 10:
            ctx.notify(f"slack-build-upload: job #{jid} has no posting file after {int(hf_age_mins)}m. Removing.")
            hf.unlink(missing_ok=True)
            continue

        # Case 3: phase='' with no picks after 20 min — Phase 2 stalled, reset to retry
        ht_path = HERE / "data" / "hand-tailored.json"
        cl_path = HERE / "data" / "cover-letters.json"
        try:
            has_picks = ht_path.exists() and str(jid) in json.loads(ht_path.read_text())
            has_letter = cl_path.exists() and str(jid) in json.loads(cl_path.read_text())
        except Exception:
            has_picks = has_letter = False

        if phase not in ("picked", "failed") and not (has_picks and has_letter):
            if hf_age_mins > 20:
                # Reset so Phase 2 retries on next wake
                handoff.pop("check_output", None)
                handoff["phase"] = ""
                stall_resets = handoff.get("stall_resets", 0) + 1
                handoff["stall_resets"] = stall_resets
                hf.write_text(json.dumps(handoff, indent=2))
                if stall_resets >= 3:
                    ctx.notify(f"slack-build-upload: job #{jid} stalled {stall_resets} times — Phase 2 may need attention.")
            continue  # wait for Phase 2

        if phase != "picked":
            # Safety net: picks exist but phase wasn't set — promote to picked
            if has_picks and has_letter:
                handoff["phase"] = "picked"
                handoff["auto_retries"] = handoff.get("auto_retries", 0) + 1
                hf.write_text(json.dumps(handoff, indent=2))
            else:
                continue

        passed, output = run_build(jid)

        if not passed:
            fails = [l for l in output.splitlines() if l.startswith("FAIL")]
            # Auto-repair bridge FAILs and retry once
            repaired = _repair_missing_roles(jid, output)
            if repaired:
                passed, output = run_build(jid)
                fails = [l for l in output.splitlines() if l.startswith("FAIL")]
            repaired = (not passed) and _repair_bridge_fails(jid, output)
            if repaired:
                passed, output = run_build(jid)
                fails = [l for l in output.splitlines() if l.startswith("FAIL")]

            if not passed:
                # Still failing after repair — mark failed so agent can re-pick
                handoff["phase"] = "failed"
                handoff["check_output"] = output[:2000]
                hf.write_text(json.dumps(handoff, indent=2))
                ctx.notify(f"slack-build-upload: job #{jid} still failing after auto-repair: {'; '.join(f[:60] for f in fails[:3])}")
                continue

        output_files = find_output_files(jid)
        if not output_files:
            ctx.notify(f"slack-build-upload: job #{jid} built but no output files found.")
            continue

        for fpath in output_files:
            slack_upload_file(token, channel_id, thread_ts,
                              fpath, os.path.basename(fpath))

        company = get_company(jid)
        # Placeholders ("Company", "unknown") mean intake could not read the name, so leave it out
        label = "" if company.strip().lower() in ("company", "unknown", "") else f"{company}: "
        slack_reply(token, channel_id, thread_ts,
            f"✅ {label}{len(output_files)} files attached." + _gap_summary(jid))

        mark_tailored(jid)
        hf.unlink()
        built += 1

    if built:
        ctx.notify(f"slack-build-upload: uploaded files for {built} job(s).")
