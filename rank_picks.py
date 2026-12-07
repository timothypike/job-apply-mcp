"""Rank resume.json bullets (per role) and projects for one job posting.

Usage: .venv-tailor/bin/python rank_picks.py <job_id>

Each bullet or project gets a set of terms: the resume.json skills it mentions, a project's optional
"keywords" list, and the work concepts in CONCEPTS it mentions (recovery, reconciliation and so on). Its score is how many of those terms the posting names. A skill also
matches by its short name, so "AWS Lambda" matches "Lambda" and "Amazon Redshift" matches "Redshift".
Ties keep resume.json order.

hand_tailor.py uses this ranking when a pick leaves a role's bullets or the projects list out
(top 3 bullets per role, top 2 projects). screen_check.py warns when a pick leaves out the
top-scoring bullet of a role or the top-scoring project. The ranking only orders items; their text
is never changed.
"""
import os, re, sys

TOP_PROJECTS = 2
TOP_BULLETS = 3
_PREFIX = re.compile(r"^(AWS|Amazon)\s+", re.I)


def _base(term):
    return re.sub(r"\s*\(.*\)$", "", term).strip()


def _variants(term):
    """The term, its short form without an AWS/Amazon prefix, and each half of a slash pair (ETL/ELT)."""
    base = _base(term)
    out = [base]
    short = _PREFIX.sub("", base)
    if short != base and len(short) >= 2:
        out.append(short)
    if "/" in base and " " not in base:
        out += [p for p in base.split("/") if len(p) >= 2]
    return out


def _word_in(term, text):
    return re.search(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(term), text, re.I) is not None


def _mentions(term, text):
    if term in CONCEPTS:
        return re.search(CONCEPTS[term], text, re.I) is not None
    return any(_word_in(v, text) for v in _variants(term))


def _skills(src):
    return [s for items in src.get("skills", {}).values() for s in items]


# Work concepts that bank skill names do not cover. A concept counts when the bullet or project and the
# posting both match its pattern, so "replayed" in a bullet meets "restart/recovery" in a posting.
CONCEPTS = {
    "data quality": r"data[- ]quality|validat",
    "ETL": r"\bETL\b|\bELT\b|ingest",
    "recovery": r"recover|replay|restart|dead[- ]letter|failure handling|error handling|retr(y|ies)",
    "reconciliation": r"reconcil",
    "late data": r"late[- ]arriving|late data",
    "real time": r"real[- ]time|event[- ]driven|streaming",
    "dashboards": r"dashboard|scorecard|visuali[sz]",
    "reporting": r"\breport",
    "metrics": r"\bmetric|\bKPI",
    "alerting": r"\balert|monitor",
    "automation": r"automat",
    "testing": r"\btest",
    "forecasting": r"forecast|predict|machine learning|\bML\b",
    "APIs": r"\bAPIs?\b|interface",
    "cost": r"\bcost",
    "data modeling": r"data model",
    "mentoring": r"mentor|train(ed|ing)? (new|team)|cross-train",
    "stakeholders": r"stakeholder|partners|leaders",
}


def _concepts(text):
    return {name for name, pat in CONCEPTS.items() if re.search(pat, text, re.I)}


def item_terms(body, src, keywords=()):
    """Bank skills the text mentions, plus extra keywords and shared concepts, de-duplicated by name."""
    terms = [_base(s) for s in _skills(src) if _mentions(s, body)] + list(keywords)
    terms += sorted(_concepts(body))
    seen, out = set(), []
    for t in terms:
        keys = {v.lower() for v in _variants(t)}  # "AWS Lambda"/"Lambda" and "ETL/ELT"/"ETL" are one term
        if t and not keys & seen:
            seen |= keys
            out.append(t)
    return out


def _score(terms, posting):
    matched = [t for t in terms if _mentions(t, posting)]
    return len(matched), matched


def rank(posting, src):
    """Projects as [(index, score, matched_terms)], best first."""
    rows = []
    for i, p in enumerate(src.get("projects", [])):
        terms = item_terms("%s %s" % (p.get("name", ""), p.get("text", "")), src, p.get("keywords", []))
        rows.append((i,) + _score(terms, posting))
    return sorted(rows, key=lambda r: (-r[1], r[0]))


def rank_bullets(posting, src, role):
    """One role's bullets as [(index, score, matched_terms)], best first."""
    job = next((j for j in src.get("experience", []) if j["role"] == role), None)
    if job is None:
        return []
    rows = [(i,) + _score(item_terms(b, src), posting) for i, b in enumerate(job["bullets"])]
    return sorted(rows, key=lambda r: (-r[1], r[0]))


def top(posting, src, n=TOP_PROJECTS):
    return [i for i, _, _ in rank(posting, src)[:n]]


def top_bullets(posting, src, role, n=TOP_BULLETS):
    return [i for i, _, _ in rank_bullets(posting, src, role)[:n]]


def main(jid):
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    import tailor_local
    tailor_local.sync()
    src = tailor_local.load_tailor().RESUME_DATA
    posting = open(os.path.join(here, "data", "job-%d.txt" % jid), encoding="utf-8", errors="replace").read()
    print("Projects")
    for i, score, matched in rank(posting, src):
        print("  %d  score %d  %s  [%s]" % (i, score, src["projects"][i]["name"], ", ".join(matched)))
    print("  default pick: %s" % top(posting, src))
    for job in src["experience"]:
        print(job["role"])
        for i, score, matched in rank_bullets(posting, src, job["role"]):
            print("  %d  score %d  %s...  [%s]" % (i, score, job["bullets"][i][:60], ", ".join(matched)))
        print("  default pick: %s" % top_bullets(posting, src, job["role"]))


if __name__ == "__main__":
    main(int(sys.argv[1]))
