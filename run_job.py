"""Build, check and deliver one hand-tailored job in one step.

Usage: .venv-tailor/bin/python run_job.py <job_id> [<job_id> ...]
Runs hand_tailor.py, build_pdf.py and screen_check.py. Only FAIL lines block a job: WARN lines are
printed for review but do not stop it. On a Mac the four files are then copied to
~/Desktop/resumes/<Company>-<id>/. On EC2 (Linux) the files stay in applications/, where the Slack
upload step reads them. Exit code is 1 only when a job has a FAIL.
The picks in data/hand-tailored.json (with "ref" and "gaps") and the letter in
data/cover-letters.json must already exist. See TAILORING.md.
"""
import os, re, shutil, sqlite3, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable


def run(jid):
    subprocess.run([PY, os.path.join(HERE, "hand_tailor.py"), str(jid)], check=True, capture_output=True)
    subprocess.run([PY, os.path.join(HERE, "build_pdf.py"), str(jid)], check=True, capture_output=True)
    out = subprocess.run([PY, os.path.join(HERE, "screen_check.py"), str(jid),
                          os.path.join(HERE, "data", "job-%d.txt" % jid)], capture_output=True, text=True).stdout
    print("== #%d" % jid)
    print(out)
    lines = out.splitlines()
    fails = [l for l in lines if l.startswith("FAIL")]
    warns = [l for l in lines if l.startswith("WARN")]
    if fails:
        print("Not delivered: fix the FAIL lines above and run again.")
        return False
    if warns:
        print("Passed with %d WARN line(s) above. Review them, they do not block delivery." % len(warns))
    if sys.platform != "darwin":
        return True  # EC2: files stay in applications/ for the Slack upload step
    company = sqlite3.connect(os.path.join(HERE, "data", "jobs.db")).execute(
        "select company from jobs where id=?", (jid,)).fetchone()[0]
    name = re.sub(r"[^A-Za-z0-9]+", "-", company).strip("-") + "-%d" % jid
    dst = os.path.expanduser(os.path.join("~", "Desktop", "resumes", name))
    os.makedirs(dst, exist_ok=True)
    for f in os.listdir(os.path.join(HERE, "applications", name)):
        shutil.copy2(os.path.join(HERE, "applications", name, f), dst)
    print("Copied to", dst)
    return True


if __name__ == "__main__":
    ok = all([run(int(x)) for x in sys.argv[1:]])
    sys.exit(0 if ok else 1)
