"""Screening checks for one hand-tailored application. Run after hand_tailor.py.

Usage: .venv-tailor/bin/python screen_check.py <job_id> <posting.txt>
Exit code 1 if any FAIL. Each rule names where it comes from (see TAILORING.md).
"""
import json, os, re, sqlite3, sys, copy
from docx import Document

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tailor_local, hand_tailor, rank_picks

# Tools often named in data postings. Used only to REPORT gaps; never added to a resume.
COMMON_TOOLS = [
    # Cloud platforms and warehouses
    "Julia", "dbt", "BigQuery", "Google Cloud Storage", "GCP", "Snowflake", "Databricks", "Airflow",
    "Kafka", "Spark", "PySpark", "Scala", "Azure", "Kubernetes", "Docker", "Tableau", "Power BI", "Looker",
    "Terraform", "PostgreSQL", "MySQL", "MongoDB", "Redshift", "Glue", "Iceberg", "Fivetran", "R", "Go",
    "Streamlit", "Snowpark", "Snowflake Cortex", "DAX", "Power Query", "SAS", "SSIS", "Informatica",
    "TensorFlow", "PyTorch", "SQL Server", "EDI", "HIPAA", "HL7", "FHIR", "Oracle", "Azure Data Factory",
    # Additional tools appearing frequently in data engineering postings
    "Dagster", "Flink", "Microsoft Fabric", "FastAPI", "dbt Core", "dbt Cloud",
    "RAG", "LangChain", "LangGraph", "Prefect", "Celery", "Hive", "HBase", "Cassandra",
    "ClickHouse", "DuckDB", "Presto", "Trino", "Delta Lake", "Apache Beam",
    "Grafana", "Prometheus", "Datadog", "Splunk", "Dynatrace",
    "Stitch", "Matillion", "Talend", "MuleSoft", "NiFi",
    "Power BI", "Tableau", "Qlik", "Sisense",
]
BANNED = ["demonstrating", "ensuring", "leveraging", "leverage", "robust", "seamless", "passionate", "dynamic",
          "results-driven", "proven track record", "i am writing to", "i'm applying", "i am excited", "i am thrilled"]
AI_WORDS = ["delve", "delves", "delving", "showcase", "showcasing", "underscore", "underscores", "intricate",
            "pivotal", "notably", "meticulous", "realm", "garnered", "boasts", "testament", "tapestry", "landscape",
            "foster", "fostering", "crucial", "comprehensive", "enhance", "enhancing", "invaluable", "unwavering",
            "additionally", "furthermore", "moreover", "elevate", "embark", "vibrant", "nuanced", "spearheaded",
            "synergy", "cutting-edge", "game-changer", "thrive", "excited to"]
ING_TAILS = ["ensuring", "enabling", "allowing", "highlighting", "showcasing", "reflecting", "demonstrating",
             "underscoring", "contributing", "fostering", "driving", "empowering"]

# NOTE: results is LOCAL to main() to prevent cross-job accumulation when this module is
# imported and called multiple times in one process (e.g. the cron runs several jobs).
_results = None  # sentinel; main() assigns a fresh list each call


def check(ok, rule, detail="", warn=False):
    _results.append(("PASS" if ok else ("WARN" if warn else "FAIL"), rule, detail))


def word_in(term, text):
    return re.search(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(term), text, re.I) is not None


def main(jid, posting_path):
    global _results
    _results = []  # fresh list each call — prevents cross-job accumulation in cron runs

    sel = json.load(open(os.path.join(HERE, "data", "hand-tailored.json")))[str(jid)]
    tailor_local.REF = sel.get("ref", os.environ.get("TAILOR_REF", "main"))
    tailor_local.sync()
    m = tailor_local.load_tailor()
    src = m.RESUME_DATA
    posting = open(posting_path).read()
    letter = json.load(open(os.path.join(HERE, "data", "cover-letters.json"))).get(str(jid), "")
    built = hand_tailor.build(sel, src, posting)
    company = sqlite3.connect(os.path.join(HERE, "data", "jobs.db")).execute(
        "select company from jobs where id=?", (jid,)).fetchone()[0]
    folder = os.path.join(HERE, "applications", re.sub(r"[^A-Za-z0-9]+", "-", company).strip("-") + "-%d" % jid)

    # 1. Truth: every line comes from resume.json. Source: Tim's rule (resume text is never rewritten).
    bank = {b for j in src["experience"] for b in j["bullets"]}
    bad = [b for j in built["experience"] for b in j["bullets"] if b not in bank]
    bad += [p["text"] for p in built["projects"] if p not in src.get("projects", [])]
    check(not bad, "Every bullet and project is word for word from resume.json", "; ".join(b[:50] for b in bad))

    # 1b. Projects fit the posting. Source: Tim's rule (feature the projects the job description points to).
    # WARN only: the ranking counts shared terms, and a person may have a reason to pick differently.
    ranked = rank_picks.rank(posting, src)
    chosen = hand_tailor.project_indices(sel, src, posting)
    best_i, best_score, best_terms = ranked[0] if ranked else (None, 0, [])
    check(best_score == 0 or best_i in chosen, "Resume features the project that best matches the posting",
          "%s matches %s" % (src["projects"][best_i]["name"], ", ".join(best_terms)) if best_i is not None else "",
          warn=True)
    # 1c. Each role leads with the bullets the posting points to. Same source and same WARN-only reason.
    missed = []
    for job in built["experience"]:
        ranked_b = rank_picks.rank_bullets(posting, src, job["role"])
        if ranked_b and ranked_b[0][1] > 0:
            top_text = next(j for j in src["experience"] if j["role"] == job["role"])["bullets"][ranked_b[0][0]]
            if top_text not in job["bullets"]:
                missed.append("%s: %s... (%s)" % (job["role"], top_text[:40], ", ".join(ranked_b[0][2])))
    check(not missed, "Each role includes its bullet that best matches the posting", "; ".join(missed), warn=True)
    # Gap terms Tim chose to bridge in the letter ("new to me, here is the comparable skill") are the
    # employer's words, so they are masked like the company name before the claim checker runs.
    gap_notes = sel.get("gaps", {})
    masked = letter.replace(company, "the company")
    for term, g in gap_notes.items():
        if g.get("bridge"):
            masked = re.sub(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(term), "the tool", masked)
    t = copy.deepcopy(built); t["coverLetter"] = masked; t.pop("projects")
    removed = m.sanitize_tailored(t)[1]
    check(not removed, "Claim checker removes nothing (skills, numbers, terms)", ", ".join(removed))

    resume_text = m.resume_to_markdown(built, src["profile"])
    skills = [s for v in built["skills"].values() for s in v]

    # 2. Title match. Source: Jobscan, title-matched resumes got 10.6x more interviews.
    title = re.search(r"Title:\s*(.+)", posting)
    title = (title.group(1).strip() if title else "")
    check(bool(title) and title.lower() in (src["profile"]["title"] + " " + built["summary"]).lower(),
          "Resume headline matches the posting title", "posting: %r, headline: %r" % (title, src["profile"]["title"]),
          warn=True)

    # 3. Must-haves in the employer's words. Source: Jobscan on Greenhouse (match decides queue order).
    base = lambda s: re.sub(r"\s*\(.*\)$", "", s)
    wanted = [s for cat in src["skills"].values() for s in cat if word_in(base(s), posting)]
    missing = [s for s in wanted if s not in skills and not word_in(s, resume_text)]
    check(not missing, "Every bank skill the posting names is on the resume", ", ".join(missing))
    gaps = [g for g in COMMON_TOOLS if word_in(g, posting) and not word_in(g, json.dumps(src))]
    check(True, "Posting tools Tim does not have (not added)", ", ".join(gaps) or "none")
    # 3b. Every gap is handled: bridged in the letter with a comparable resume skill, or flagged to Tim.
    #     Source: Tim's rule (report essential gaps or note a comparable skill in the cover letter).
    unhandled = [g for g in gaps if g not in gap_notes]
    check(not unhandled, "Every posting gap is bridged in the letter or flagged to Tim", ", ".join(unhandled))
    sents_all = re.split(r"(?<=[.!?])\s+", letter)
    bad_bridge = [term for term, g in gap_notes.items() if g.get("bridge") and not (
        word_in(g["bridge"], resume_text) and any(word_in(term, s) and word_in(g["bridge"], s) for s in sents_all))]
    check(not bad_bridge, "Each bridged gap is named in the letter next to a skill on the resume", ", ".join(bad_bridge))
    flagged = ["%s (%s)" % (k, g.get("note", "")) for k, g in gap_notes.items() if not g.get("bridge")]
    check(True, "Gaps flagged to Tim (not in the letter)", "; ".join(flagged) or "none")

    # 4. Skills list size. Source: hiring guides say 8 to 20 posting-matched hard skills.
    check(8 <= len(skills) <= 20, "Skills list has 8 to 20 entries", str(len(skills)))

    # 5. Length. Source: Tim's preference, one to one and a half pages (about 750 words).
    words = len(resume_text.split())
    check(words <= 750, "Resume is at most about 1.5 pages", "%d words" % words)

    # 6. Plain voice. Source: Tim's preference (no em dashes, no stock phrases).
    for name, text in (("resume", resume_text), ("letter", letter)):
        hits = [b for b in BANNED if b in text.lower()] + (["em dash"] if "\u2014" in text else [])
        check(not hits, "No em dashes or stock phrases in the %s" % name, ", ".join(hits))

    # 7. Cover letter. Length source: guides say 250 to 400 words; ResumeLab survey, 82% of HR want one page or less.
    #    Shape source: Tim's own edited letters (lessons).
    n = len(letter.split())
    check(250 <= n <= 400, "Cover letter is 250 to 400 words", "%d words" % n)
    check("spent over seven years at Amazon" in letter and "business intelligence and data engineering roles" in letter,
          "Letter uses Tim's opening")
    check("I look forward to hearing from you." in letter and letter.strip().endswith("Best,\nTim Pike"),
          "Letter uses Tim's close")
    check(company.split()[0].lower() in letter.lower(), "Letter names the company")

    # 7b. Sounds natural (AI-writing tells). Sources: Kobak et al., Science Advances 2025 (words LLMs overuse);
    #     Wikipedia "Signs of AI writing" (negative parallelism, -ing tails, rule of three).
    #     Sentence-length variation is a heuristic ("burstiness", as used by AI detectors); threshold is ours.
    for name, text in (("letter", letter), ("resume", resume_text)):
        low = text.lower()
        vocab = [w for w in AI_WORDS if word_in(w, low)]
        check(not vocab, "No words LLMs overuse in the %s" % name, ", ".join(vocab), warn=(name == "resume"))
        neg = re.findall(r"\b(?:not (?:just|only|merely)\b[^.]{0,80}\bbut\b|it'?s not\b[^.]{0,60}\bit'?s\b)", low)
        check(not neg, "No 'not X, but Y' lines in the %s" % name, "; ".join(neg))
        tails = re.findall(r", (%s)\b" % "|".join(ING_TAILS), low)
        check(not tails, "No trailing '-ing' explainer clauses in the %s" % name, ", ".join(tails))
    sents = [s for s in re.split(r"(?<=[.!?])\s+", " ".join(letter.split("\n\n")[1:-2])) if len(s.split()) > 2]
    lens = [len(s.split()) for s in sents]
    mean = sum(lens) / len(lens)
    cv = (sum((x - mean) ** 2 for x in lens) / len(lens)) ** 0.5 / mean
    check(cv >= 0.3, "Letter sentence lengths vary (not uniform)", "variation %.2f, lengths %s" % (cv, lens))
    starts = [s.split()[0].lower() for s in sents]
    runs = [starts[i] for i in range(len(starts) - 2) if starts[i] == starts[i + 1] == starts[i + 2]]
    check(not runs, "No three sentences in a row start with the same word", ", ".join(runs))
    triples = re.findall(r"\b\w+, \w+(?: \w+)?,? and \w+", letter)
    check(len(triples) <= 2, "At most two 'X, Y and Z' lists in the letter", "; ".join(triples), warn=True)

    # 8. Parse safety. Source: Jobscan, tables and header/footer text break ATS parsing.
    for f in ("Tim_Pike_Resume.docx", "Tim_Pike_Cover_Letter.docx"):
        doc = Document(os.path.join(folder, f))
        hf = any(p.text.strip() for s in doc.sections for p in s.header.paragraphs + s.footer.paragraphs)
        cols = [s._sectPr.xpath("./w:cols/@w:num") for s in doc.sections]
        check(not doc.tables and not hf and all(c in ([], ["1"]) for c in cols),
              "%s: one column, no tables, nothing in header or footer" % f)

    # 9. PDF copies (when built) read back as real text, every resume line intact. Source: Jobscan (parse safety).
    pdf_path = os.path.join(folder, "Tim_Pike_Resume.pdf")
    if os.path.exists(pdf_path):
        from pypdf import PdfReader
        norm = lambda s: re.sub(r"\s+", " ", s.replace("**", "")).strip()
        got = norm(" ".join(p.extract_text() for p in PdfReader(pdf_path).pages))
        lost = [l[2:] for l in resume_text.splitlines() if l.startswith("- ") and norm(l[2:]) not in got]
        check(not lost, "Resume PDF text reads back with every line intact", "; ".join(x[:40] for x in lost))
        lp = os.path.join(folder, "Tim_Pike_Cover_Letter.pdf")
        if os.path.exists(lp):
            lt = norm(" ".join(p.extract_text() for p in PdfReader(lp).pages))
            check(norm(letter.replace("\n", " ")) == lt, "Cover letter PDF text matches the letter")

    # 10. No semicolons. Source: Tim's preference (also breaks natural sentence rhythm).
    for name, text in (("resume", resume_text), ("letter", letter)):
        check(";" not in text, "No semicolons in the %s" % name)

    # 11. No resume bullet starts with 'I'. Source: industry standard — bullets imply first person.
    i_bullets = [b for j in built["experience"] for b in j.get("bullets", []) if re.match(r"^I\b", b.strip())]
    check(not i_bullets, "No resume bullet starts with 'I'", "; ".join(b[:50] for b in i_bullets))

    # 12. At least one quantified bullet. Source: Jobscan/Zety — numbers improve interview rates. WARN only.
    quantified = [b for j in built["experience"] for b in j.get("bullets", [])
                  if re.search(r'\b\d[\d,%.]*\b|\$\d', b)]
    check(bool(quantified), "Resume has at least one quantified bullet", "none found", warn=True)

    # 13. Long sentences. Source: Hemingway App — over 28 words is hard to scan. WARN only.
    #     Resume: skip markdown structural lines (headers, bullets, contact line).
    #     Letter: split on paragraph breaks first, then on sentence-ending punctuation.
    for name, text in (("resume", resume_text), ("letter", letter)):
        if name == "resume":
            prose = " ".join(
                line for line in text.splitlines()
                if not line.strip().startswith(("#", "-", "*"))
                and "|" not in line
            )
            candidates = re.split(r'(?<=[.!?])\s+', prose)
        else:
            # Letter: treat each paragraph as its own block to avoid merging greeting + body
            paras = [p.strip() for p in text.split("\n\n") if p.strip()]
            candidates = []
            for p in paras:
                candidates.extend(re.split(r'(?<=[.!?])\s+', p))
        long = [s.strip() for s in candidates
                if len(s.split()) > 28 and len(s.strip()) > 20
                and not re.match(r'^(Hi |Dear |Best,|Tim Pike)', s.strip())]
        check(not long, "No prose sentences over 28 words in the %s" % name,
              "; ".join(s[:70] + "..." for s in long), warn=True)

    # 14. Passive voice overuse. Source: Jobscan/Zety — active voice is stronger in bullets. WARN only.
    for name, text in (("resume", resume_text), ("letter", letter)):
        passive = re.findall(r'\b(?:was|were|is|are|been|being)\s+\w+ed\b', text, re.I)
        check(len(passive) <= 2, "No more than 2 passive-voice phrases in the %s" % name,
              "%d found: %s" % (len(passive), "; ".join(passive[:3])), warn=True)

    # 15. Contact block completeness. Source: ATS requirement — missing contact blocks screening.
    prof = src["profile"]
    for field in (prof["email"], prof["phone"], "linkedin.com", "github.com"):
        check(field in resume_text, "Contact block contains %s" % field)

    for status, rule, detail in _results:
        print("%-4s %s%s" % (status, rule, (": " + detail) if detail else ""))
    return 1 if any(r[0] == "FAIL" for r in _results) else 0


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), sys.argv[2]))
