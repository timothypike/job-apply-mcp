"""Fill title/company/location for saved jobs from LinkedIn's public guest endpoint.
Also writes a JSON summary (level, applicants, apply type, description snippet) to the path in argv[1]."""
import html, json, re, sqlite3, sys, time, urllib.request
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

DB = str(Path(__file__).parent / "data" / "jobs.db")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def text(s):
    return html.unescape(re.sub(r"<[^>]+>", " ", s or "")).strip()


def grab(pat, page):
    m = re.search(pat, page, re.S)
    return re.sub(r"\s+", " ", text(m.group(1))) if m else ""


def fetch(row):
    jid, lid = row
    url = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{lid}"
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            page = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace")
            break
        except Exception as e:
            if attempt == 2:
                return {"id": jid, "linkedin_id": lid, "error": str(e)}
            time.sleep(2 + attempt * 3)
    crit = dict(re.findall(r'description__job-criteria-subheader">\s*(.*?)\s*</h3>.*?criteria-text[^>]*>\s*(.*?)\s*</span>', page, re.S))
    desc = grab(r'show-more-less-html__markup[^>]*>(.*?)</div>', page)
    return {
        "id": jid, "linkedin_id": lid,
        "title": grab(r'topcard__title[^>]*>(.*?)</h2>', page),
        "company": grab(r'topcard__org-name-link[^>]*>(.*?)</a>', page) or grab(r'topcard__flavor">(.*?)</span>', page),
        "location": grab(r'topcard__flavor topcard__flavor--bullet">(.*?)</span>', page),
        "posted": grab(r'posted-time-ago__text[^>]*>(.*?)</span>', page),
        "applicants": grab(r'num-applicants__caption[^>]*>(.*?)<', page),
        "closed": "No longer accepting applications" in page,
        "easy_apply": "apply-button--offsite" not in page and "Easy Apply" in page,
        "level": text(crit.get("Seniority level", "")),
        "type": text(crit.get("Employment type", "")),
        "salary": grab(r'compensation__salary[^>]*>(.*?)</div>', page),
        "desc": desc[:6000],
    }


def main(out):
    c = sqlite3.connect(DB)
    rows = c.execute("select id, linkedin_id from jobs order by id").fetchall()
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(fetch, rows))
    now = datetime.now().isoformat(timespec="seconds")
    for r in res:
        if r.get("title"):
            c.execute("update jobs set title=coalesce(title, ?), company=coalesce(company, ?), "
                      "location=coalesce(location, nullif(?, '')), updated_at=? where id=?",
                      (r["title"], r["company"], r["location"], now, r["id"]))
    c.commit()
    json.dump(res, open(out, "w"), indent=1)
    ok = sum(1 for r in res if r.get("title"))
    print(f"{ok}/{len(res)} fetched; errors: {[r['id'] for r in res if not r.get('title')]}")


if __name__ == "__main__":
    main(sys.argv[1])
