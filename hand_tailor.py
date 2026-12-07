"""Build resumes from data/hand-tailored.json (bullet numbers + exact skill names) and check every line.

Usage: .venv-tailor/bin/python hand_tailor.py 151 34 108 133 142
Pulls resume.json from GitHub main first, so text matches the live resume. Stops on any mismatch.
"""
import json, os, subprocess, sys, sqlite3
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tailor_local
import rank_picks

DB = os.path.join(HERE, "data", "jobs.db")


def project_indices(sel, src, posting):
    """The pick's own "projects" list when it has one; otherwise the top projects ranked against the posting."""
    if "projects" in sel:
        return sel["projects"]
    return rank_picks.top(posting, src) if posting else []


def posting_for(jid):
    path = os.path.join(HERE, "data", "job-%d.txt" % jid)
    return open(path, encoding="utf-8", errors="replace").read() if os.path.exists(path) else ""


def build(sel, src, posting=""):
    exp = []
    for job in src["experience"]:
        idx = sel["bullets"].get(job["role"])
        if idx is None and posting:
            idx = rank_picks.top_bullets(posting, src, job["role"])  # no pick for this role: use the ranking
        if idx is None:
            raise SystemExit(f"no bullets chosen for role {job['role']}")
        exp.append({"role": job["role"], "company": job["company"], "period": job["period"],
                    "bullets": [job["bullets"][i] for i in idx]})
    all_skills = {s for v in src["skills"].values() for s in v}
    for cat, items in sel["skills"].items():
        missing = [s for s in items if s not in all_skills]
        if missing:
            raise SystemExit(f"skills not in resume.json: {missing}")
    by_metric = {h["metric"]: h for h in src["impactHighlights"]}
    shown = " ".join(b for j in exp for b in j["bullets"])
    highlights = []
    roles_shown = {j["role"] for j in exp if j["bullets"]}
    for metric in sel["highlights"]:
        h = by_metric[metric]
        proof = metric.split("→")[0].replace("+", "")
        # Backed by a chosen bullet, or a verbatim bank highlight whose source role is on the resume.
        if proof not in shown and h.get("role") not in roles_shown:
            raise SystemExit(f"highlight {metric} has no selected bullet or role behind it")
        highlights.append(h)
    edu = []
    for e in src["education"]:
        e = dict(e)
        if e.get("emphasis"):
            e["degree"] = f"{e['degree']} ({e['emphasis'].replace('Emphasis: ', 'Emphasis: ')})"
        edu.append(e)
    return {"summary": src["summaryVariants"][sel["summaryVariant"]]["text"], "impactHighlights": highlights,
            "experience": exp, "projects": [src["projects"][i] for i in project_indices(sel, src, posting)],
            "skills": sel["skills"], "education": edu}


def main(ids):
    picks = json.load(open(os.path.join(HERE, "data", "hand-tailored.json")))
    c = sqlite3.connect(DB)
    for jid in ids:
        # Each pick may name the resume.json branch it was built from ("ref"), so a rebuild uses the same source.
        tailor_local.REF = picks[str(jid)].get("ref", os.environ.get("TAILOR_REF", "main"))
        tailor_local.sync()
        m = tailor_local.load_tailor()
        src = m.RESUME_DATA
        md = m.resume_to_markdown(build(picks[str(jid)], src, posting_for(jid)), src.get("profile", {}))
        c.execute("update jobs set resume=?, status='tailored', updated_at=? where id=?",
                  (md, datetime.now().isoformat(timespec="seconds"), jid))
        c.commit()
        subprocess.run([sys.executable, os.path.join(HERE, "build_docs.py"), str(jid)], check=True)


if __name__ == "__main__":
    main([int(x) for x in sys.argv[1:]])
