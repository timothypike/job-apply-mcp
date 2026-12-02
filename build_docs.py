"""Write one resume .docx and one cover letter .docx per job from the saved tailored text.

Usage: python build_docs.py <job_id> [<job_id> ...]
Files go to applications/<company>-<job_id>/ next to this script.
Cover letters come from data/cover-letters.json when present (Tim's template), else the saved letter.
"""
import json, os, re, sqlite3, sys
from docx import Document
from docx.shared import Pt, RGBColor, Inches
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "data", "jobs.db")
LETTERS = os.path.join(HERE, "data", "cover-letters.json")
GRAY = RGBColor(0x44, 0x44, 0x44)


def add_runs(par, text):
    """Render **bold** spans; everything else plain."""
    for i, part in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
        if part:
            par.add_run(part).bold = bool(i % 2)


def resume_docx(md, path):
    doc = Document()
    # Margins: 0.6 inch all sides — fits one page, ATS-safe (no text in header/footer)
    for section in doc.sections:
        section.top_margin = Inches(0.6)
        section.bottom_margin = Inches(0.6)
        section.left_margin = Inches(0.65)
        section.right_margin = Inches(0.65)
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10.5)
    # Tight paragraph spacing: no space before, 2pt after — keeps resume compact
    doc.styles["Normal"].paragraph_format.space_before = Pt(0)
    doc.styles["Normal"].paragraph_format.space_after = Pt(2)
    doc.styles["Normal"].paragraph_format.line_spacing = Pt(13)
    for line in md.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("# "):
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(1)
            r = p.add_run(s[2:])
            r.bold, r.font.size = True, Pt(18)
        elif s.startswith("## "):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(5)
            p.paragraph_format.space_after = Pt(1)
            r = p.add_run(s[3:].upper())
            r.bold, r.font.size, r.font.color.rgb = True, Pt(11), GRAY
        elif s.startswith("### "):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(3)
            p.paragraph_format.space_after = Pt(1)
            r = p.add_run(s[4:])
            r.bold = True
        elif s.startswith("- "):
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.space_after = Pt(1)
            p.paragraph_format.line_spacing = Pt(12.5)
            add_runs(p, s[2:])
        else:
            add_runs(doc.add_paragraph(), s)
    doc.save(path)


def letter_docx(text, path):
    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(1.0)
        section.bottom_margin = Inches(1.0)
        section.left_margin = Inches(1.0)
        section.right_margin = Inches(1.0)
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(11)
    doc.styles["Normal"].paragraph_format.line_spacing = Pt(14)
    for para in text.split("\n\n"):
        p = doc.add_paragraph(para.strip())
        p.paragraph_format.space_after = Pt(10)
    doc.save(path)


def main(ids):
    letters = json.load(open(LETTERS)) if os.path.exists(LETTERS) else {}
    c = sqlite3.connect(DB)
    for jid in ids:
        company, resume, saved = c.execute("select company, resume, cover_letter from jobs where id=?", (jid,)).fetchone()
        slug = re.sub(r"[^A-Za-z0-9]+", "-", company or "job").strip("-")
        out = os.path.join(HERE, "applications", f"{slug}-{jid}")
        os.makedirs(out, exist_ok=True)
        resume_docx(resume, os.path.join(out, "Tim_Pike_Resume.docx"))
        letter = letters.get(str(jid))
        if letter:
            letter_docx(letter, os.path.join(out, "Tim_Pike_Cover_Letter.docx"))
        else:
            print(f"  no approved cover letter for #{jid} in data/cover-letters.json; skipped the letter")
        print(out)


if __name__ == "__main__":
    main([int(x) for x in sys.argv[1:]])
