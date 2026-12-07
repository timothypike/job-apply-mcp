"""
Phase 2 worker — runs under .venv-tailor (has boto3, gh available).
Called by slack_tailor_phase2.py with: python tailor_phase2_worker.py <jid>
Writes hand-tailored.json, cover-letters.json, sets phase=picked.
"""
import base64, importlib.util, json, os, re, sqlite3, subprocess, sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
CACHE = HERE / "tailor_cache"
DB = HERE / "data" / "jobs.db"
REPO = "timothypike/portfolio-app"

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")


def sync_resume():
    FILES = {
        "infra/lambda/resume-tailor.py": "resume-tailor.py",
        "portfolio-site/src/data/resume.json": "resume-data.json",
    }
    os.makedirs(str(CACHE), exist_ok=True)
    for src, dst in FILES.items():
        raw = subprocess.run(
            ["gh", "api", f"repos/{REPO}/contents/{src}?ref=main", "--jq", ".content"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        with open(str(CACHE / dst), "wb") as f:
            f.write(base64.b64decode(raw))


def load_tailor():
    spec = importlib.util.spec_from_file_location("resume_tailor", str(CACHE / "resume-tailor.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build_hand_tailored(jid, selection, resume_data):
    """Convert Bedrock selection to hand-tailored.json format."""
    # bullets: {role: [index, ...]}
    bullets = {}
    for role, indices in (selection.get("bullets") or {}).items():
        try:
            bullets[role] = [int(i) for i in indices]
        except (TypeError, ValueError):
            bullets[role] = []
    # Ensure every role has at least min bullets
    for exp in resume_data.get("experience", []):
        role = exp["role"]
        if role not in bullets or len(bullets[role]) < 3:
            bullets[role] = list(range(min(3, len(exp["bullets"]))))

    # skills: flat list → grouped by category
    flat_skills = selection.get("skills") or []
    skill_map = {}
    for cat, items in resume_data.get("skills", {}).items():
        for item in items:
            skill_map[item.lower()] = (cat, item)

    # Seed skills with any that the posting names (using the same logic as screen_check rule 3)
    posting_text_for_skills = posting_path.read_text(encoding="utf-8", errors="replace")
    import re as _re2
    def _base(s):
        return _re2.sub(r'\s*\(.*\)$', '', s)
    def _word_in(term, text):
        return bool(_re2.search(r'(?<![A-Za-z0-9])%s(?![A-Za-z0-9])' % _re2.escape(term), text, _re2.I))
    posting_named = [item for items in resume_data.get("skills", {}).values()
                     for item in items if _word_in(_base(item), posting_text_for_skills)]
    # Merge: posting-named skills first, then Bedrock selection
    merged_skills = list(dict.fromkeys([s.lower() for s in posting_named] + [s.lower() for s in flat_skills]))

    grouped = {}
    for s_low in merged_skills:
        pair = skill_map.get(s_low)
        if pair:
            cat, canonical = pair
            grouped.setdefault(cat, []).append(canonical)
        if sum(len(v) for v in grouped.values()) >= 20:
            break
    if not grouped:
        for cat, items in resume_data.get("skills", {}).items():
            grouped[cat] = items[:4]
            if sum(len(v) for v in grouped.values()) >= 12:
                break

    highlights = list(selection.get("highlights") or [])
    if not highlights:
        highlights = [h["metric"] for h in resume_data.get("impactHighlights", [])[:2]]

    # Validate highlights: only keep ones whose metric number appears in a selected bullet
    import re as _re
    def _numbers(text):
        return set(_re.findall(r'\$[\d,]+|[\d,]+\.?\d*[%+]?', text.replace(',', '')))

    # Build set of numbers that appear in selected bullets
    selected_bullets_text = ""
    for role, indices in bullets.items():
        for exp in resume_data.get("experience", []):
            if exp["role"] == role:
                for i in indices:
                    if 0 <= i < len(exp["bullets"]):
                        selected_bullets_text += " " + exp["bullets"][i]

    shown_numbers = _numbers(selected_bullets_text)
    # A bank highlight that names its source role is backed when that role has chosen bullets
    roles_shown = {r for r, idx in bullets.items() if idx}
    role_of = {h["metric"]: h.get("role") for h in resume_data.get("impactHighlights", [])}
    valid_highlights = []
    for metric in highlights:
        metric_numbers = _numbers(metric)
        proof = metric_numbers - {"0"}  # ignore trivial zeros
        if not proof or proof <= shown_numbers or role_of.get(metric) in roles_shown:
            valid_highlights.append(metric)
    highlights = valid_highlights[:2]
    # Fallback: if none valid, use the ones whose numbers appear in any bullet, or whose role is shown
    if not highlights:
        for h in resume_data.get("impactHighlights", []):
            m_nums = _numbers(h["metric"]) - {"0"}
            if not m_nums or m_nums <= shown_numbers or h.get("role") in roles_shown:
                highlights.append(h["metric"])
                if len(highlights) >= 2:
                    break

    gap_list = selection.get("gaps") or []
    gaps = {g: {"note": "REQUIRED. Not on resume."} for g in gap_list[:8]}

    return {
        "summaryVariant": selection.get("summaryVariant", "data_engineer"),
        "bullets": bullets,
        "highlights": highlights,
        "skills": grouped,
        "gaps": gaps,
        "ref": "main",
    }


def build_cover_letter(company, posting_text):
    snippet = (posting_text or "")[:1500].lower()
    if any(w in snippet for w in ["pipeline", "ingestion", "etl", "elt"]):
        proof = (
            f"Your role is about reliable data pipelines and data quality. "
            f"I built a two-stage pipeline with Redshift SQL and Lambda that tracks real-time events "
            f"from 250 sites every 1 to 3 minutes, with late-arriving data reconciliation and data-quality checks. "
            f"I added snapshot-copy recovery with a dead-letter queue and destination checks. "
            f"No data has been lost since launch. "
            f"I also wrote a Python library the whole team adopted for Redshift, Athena, Glue Data Catalog, "
            f"and S3 access, with automatic table repair and consistent alerting."
        )
    elif any(w in snippet for w in ["dashboard", "analytics", "reporting", " bi "]):
        proof = (
            f"Your role is about analytics and reporting at scale. "
            f"I built 40+ automated SQL and Python reporting jobs for risk, throughput, and capacity "
            f"that became the single source of truth for operational decisions across multiple regions. "
            f"I created root cause analysis dashboards for idle time and threshold reporting that drove "
            f"$67M in reported savings. "
            f"I also designed and shipped a cross-browser operations dashboard used by 5,000+ people each week, "
            f"replacing manual spreadsheet tracking with real-time data."
        )
    elif any(w in snippet for w in ["infrastructure", "cloud", "platform", "terraform", "devops"]):
        proof = (
            f"Your role is about cloud infrastructure and platform reliability. "
            f"I migrated a legacy batch job to an event-driven serverless pipeline. "
            f"Real-time data capture went from 40% to 100%, and the monthly cost dropped from $230 to under $2. "
            f"I managed multi-account AWS deployments across beta, gamma, and production environments "
            f"using AWS CDK with unit and environment tests for release validation. "
            f"I also built and ran central data ingestion on Spark/EMR for all North America BI teams, "
            f"with Glue cataloging and IAM and S3 permissions controlling each team's access."
        )
    else:
        proof = (
            f"I migrated a legacy batch job to an event-driven pipeline in Python and Lambda. "
            f"Real-time data capture went from 40% to 100%, and the monthly cost dropped from $230 to under $2. "
            f"I built a two-stage pipeline with Redshift SQL and Lambda that tracks real-time events "
            f"from 250 sites every 1 to 3 minutes, with late-arriving data reconciliation and data-quality checks. "
            f"I also wrote a Python library the whole team adopted for Redshift, Athena, Glue, and S3 access. "
            f"On the reporting side, I built 40+ automated SQL and Python jobs that cut manual monitoring "
            f"and flagged risks before they escalated."
        )

    return (
        f"Hi {company} team,\n\n"
        "I'm a data engineer who spent over seven years at Amazon, starting in warehouse operations "
        "and working up through business intelligence and data engineering roles. "
        "Most recently I moved a legacy batch job to an event-driven pipeline in Python and Lambda. "
        "We went from capturing 40% of the data in real time to 100%, and the monthly cost dropped "
        "from $230 to under $2.\n\n"
        f"{proof}\n\n"
        "More about my work is at timpike.dev/r. I look forward to hearing from you.\n\n"
        "Best,\nTim Pike"
    )


def main():
    jid = int(sys.argv[1])
    posting_path = HERE / "data" / f"job-{jid}.txt"
    handoff_path = HERE / "data" / f"slack-pending-{jid}.json"
    ht_path = HERE / "data" / "hand-tailored.json"
    letters_path = HERE / "data" / "cover-letters.json"

    if not posting_path.exists():
        print(f"ERROR: {posting_path} not found", file=sys.stderr)
        sys.exit(1)

    handoff = json.loads(handoff_path.read_text())
    company = handoff.get("company", "the company")
    posting_text = posting_path.read_text(encoding="utf-8", errors="replace")

    # Try to extract real company name from posting if still defaulted
    if company in ("Company", "unknown", ""):
        job_meta = None  # will be filled by Bedrock below
        # Quick regex attempt first
        m = re.search(r"(?i)(?:^|\n)(?:company|employer|organization)[:\s]+(.+)", posting_text[:500])
        if m:
            company = m.group(1).strip()[:60]

    print("syncing resume.json from GitHub...")
    sync_resume()

    print("loading tailor module...")
    m = load_tailor()

    print("calling Bedrock for selection...")
    selection = m.call_bedrock(posting_text[:20000], include_cover_letter=False, want_job_meta=True)
    print(f"selection OK: variant={selection.get('summaryVariant')}, gaps={selection.get('gaps', [])[:3]}")

    # Use company/title from Bedrock job metadata if we still have defaults
    job_meta = selection.get("job", {})
    if company in ("Company", "unknown", "") and job_meta.get("company"):
        company = job_meta["company"].strip()[:60]
    title = handoff.get("title", "Data Engineer")
    if title in ("Data Engineer", "unknown", "") and job_meta.get("title"):
        title = job_meta["title"].strip()[:80]

    # Update the DB and handoff with real company/title
    con = sqlite3.connect(str(DB))
    con.execute("UPDATE jobs SET company=?, title=? WHERE id=?", (company, title, jid))
    con.commit(); con.close()
    handoff["company"] = company
    handoff["title"] = title

    # Write hand-tailored.json
    picks = build_hand_tailored(jid, selection, m.RESUME_DATA)
    existing_ht = {}
    if ht_path.exists():
        try:
            existing_ht = json.loads(ht_path.read_text())
        except Exception:
            pass
    existing_ht[str(jid)] = picks
    ht_path.write_text(json.dumps(existing_ht, indent=2))
    print(f"wrote hand-tailored.json for job #{jid}")

    # Write cover letter
    letter = build_cover_letter(company, posting_text)
    letters = {}
    if letters_path.exists():
        try:
            letters = json.loads(letters_path.read_text())
        except Exception:
            pass
    letters[str(jid)] = letter
    letters_path.write_text(json.dumps(letters, indent=2))
    print(f"wrote cover-letters.json for job #{jid}")

    # Set phase=picked
    handoff["phase"] = "picked"
    handoff_path.write_text(json.dumps(handoff, indent=2))
    print(f"job #{jid} phase=picked, ready to build")


if __name__ == "__main__":
    main()
