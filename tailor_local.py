"""Run the timpike.dev tailor on this Mac and write the upload files.

Usage:
  .venv-tailor/bin/python tailor_local.py 151 34 108        # job ids from data/jobs.db
  .venv-tailor/bin/python tailor_local.py 151 --desc-file posting.txt

What it does, per job:
  1. Pulls the current resume-tailor.py and resume.json from GitHub main (gh CLI), so it matches the live site.
  2. Gets the posting text from LinkedIn's public job page (or --desc-file).
  3. Calls Bedrock with your local AWS credentials (same select-only prompt as the site).
  4. Saves the resume and gaps to data/jobs.db and writes
     applications/<Company>-<id>/Tim_Pike_Resume.docx and Tim_Pike_Cover_Letter.docx.
The resume text is always your own resume.json wording; the model only chooses what to show.
"""
import argparse, base64, importlib.util, json, os, re, sqlite3, subprocess, sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "tailor_cache")
DB = os.path.join(HERE, "data", "jobs.db")
REPO = "timothypike/portfolio-app"
REF = os.environ.get("TAILOR_REF", "main")  # e.g. a PR branch, to preview resume edits before they deploy
FILES = {"infra/lambda/resume-tailor.py": "resume-tailor.py",
         "portfolio-site/src/data/resume.json": "resume-data.json"}


def sync():
    os.makedirs(CACHE, exist_ok=True)
    for src, dst in FILES.items():
        raw = subprocess.run(["gh", "api", f"repos/{REPO}/contents/{src}?ref={REF}", "--jq", ".content"],
                             check=True, capture_output=True, text=True).stdout
        with open(os.path.join(CACHE, dst), "wb") as f:
            f.write(base64.b64decode(raw))


def load_tailor():
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    spec = importlib.util.spec_from_file_location("resume_tailor", os.path.join(CACHE, "resume-tailor.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # finds resume-data.json next to itself
    return mod


def posting_text(linkedin_id):
    sys.path.insert(0, HERE)
    import fetch_details
    r = fetch_details.fetch((0, linkedin_id))
    if not r.get("desc"):
        raise SystemExit(f"Could not read LinkedIn job {linkedin_id}: {r.get('error')}. Use --desc-file.")
    return f"Company: {r.get('company', '')}\nTitle: {r.get('title', '')}\n\n{r['desc']}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("job_ids", nargs="+", type=int)
    ap.add_argument("--desc-file", help="posting text to use (only with one job id)")
    a = ap.parse_args()
    sync()
    m = load_tailor()
    c = sqlite3.connect(DB)
    for jid in a.job_ids:
        row = c.execute("select linkedin_id, company, title from jobs where id=?", (jid,)).fetchone()
        if not row:
            print(f"#{jid}: not in jobs.db"); continue
        lid, company, title = row
        desc = open(a.desc_file).read() if a.desc_file else posting_text(lid)
        tailored = m.call_bedrock(desc[:20000], include_cover_letter=False, want_job_meta=True)
        tailored, removed = m.sanitize_tailored(tailored)
        gaps = tailored.pop("gaps", [])
        tailored.pop("job", None)
        md = m.resume_to_markdown(tailored, m.RESUME_DATA.get("profile", {}))
        c.execute("update jobs set resume=?, status='tailored', notes=?, updated_at=? where id=?",
                  (md, ("Gaps: " + "; ".join(gaps)) if gaps else None, datetime.now().isoformat(timespec="seconds"), jid))
        c.commit()
        subprocess.run([sys.executable, os.path.join(HERE, "build_docs.py"), str(jid)], check=True)
        print(f"#{jid} {company} | {title}\n  gaps: {gaps or 'none'}\n  removed by checker: {removed or 'nothing'}")


if __name__ == "__main__":
    main()
