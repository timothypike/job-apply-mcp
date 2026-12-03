"""Write PDF copies of the resume and cover letter (for sites that only take PDF).

Usage: .venv-tailor/bin/python build_pdf.py <job_id> [<job_id> ...]
Same text as the .docx files. One column, real text (not images), nothing in headers or footers.
"""
import json, os, re, sqlite3, sys
from fpdf import FPDF

HERE = os.path.dirname(os.path.abspath(__file__))
FONTS_MACOS = "/System/Library/Fonts/Supplemental"
FONTS_LINUX = "/usr/share/fonts/liberation-sans"

import platform as _platform
if _platform.system() == "Darwin":
    FONTS = FONTS_MACOS
    FONT_REGULAR = "Arial.ttf"
    FONT_BOLD = "Arial Bold.ttf"
    FONT_NAME = "Arial"
else:
    FONTS = FONTS_LINUX
    FONT_REGULAR = "LiberationSans-Regular.ttf"
    FONT_BOLD = "LiberationSans-Bold.ttf"
    FONT_NAME = "Arial"  # keep name consistent so markdown=True works


def new_pdf(margin):
    pdf = FPDF(format="Letter", unit="pt")
    pdf.set_margins(margin, margin, margin)
    pdf.set_auto_page_break(True, margin)
    pdf.add_font(FONT_NAME, "", os.path.join(FONTS, FONT_REGULAR))
    pdf.add_font(FONT_NAME, "B", os.path.join(FONTS, FONT_BOLD))
    pdf.add_page()
    return pdf


def text(pdf, s, size, h, bold=False, color=(17, 17, 17), indent=0):
    pdf.set_font(FONT_NAME, "B" if bold else "", size)
    pdf.set_text_color(*color)
    pdf.set_x(pdf.l_margin + indent)
    pdf.multi_cell(pdf.epw - indent, h, s, markdown=True, align="L", new_x="LMARGIN", new_y="NEXT")


def resume_pdf(md, path):
    pdf = new_pdf(43)
    for line in md.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("# "):
            text(pdf, s[2:], 18, 22, bold=True)
        elif s.startswith("## "):
            if pdf.get_y() + 60 > pdf.page_break_trigger:
                pdf.add_page()
            pdf.ln(6)
            text(pdf, s[3:].upper(), 11, 15, bold=True, color=(68, 68, 68))
            pdf.line(pdf.l_margin, pdf.get_y(), pdf.l_margin + pdf.epw, pdf.get_y())
            pdf.ln(3)
        elif s.startswith("### "):
            pdf.ln(2)
            text(pdf, s[4:], 10, 13, bold=True)
        elif s.startswith("- "):
            pdf.set_font(FONT_NAME, "", 10)
            lines = len(pdf.multi_cell(pdf.epw - 12, 12.5, s[2:], markdown=True, dry_run=True, output="LINES"))
            if pdf.get_y() + lines * 12.5 > pdf.page_break_trigger:
                pdf.add_page()
            y = pdf.get_y()
            pdf.text(pdf.l_margin + 3, y + 9.5, "\u2022")
            text(pdf, s[2:], 10, 12.5, indent=12)
        else:
            text(pdf, s, 9.5, 12.5)
    pdf.output(path)


def letter_pdf(letter, path):
    pdf = new_pdf(72)
    for para in letter.split("\n\n"):
        text(pdf, para.strip(), 11, 15)
        pdf.ln(9)
    pdf.output(path)


def main(ids):
    letters = json.load(open(os.path.join(HERE, "data", "cover-letters.json")))
    c = sqlite3.connect(os.path.join(HERE, "data", "jobs.db"))
    for jid in ids:
        company, md = c.execute("select company, resume from jobs where id=?", (jid,)).fetchone()
        out = os.path.join(HERE, "applications", re.sub(r"[^A-Za-z0-9]+", "-", company).strip("-") + "-%d" % jid)
        os.makedirs(out, exist_ok=True)
        resume_pdf(md, os.path.join(out, "Tim_Pike_Resume.pdf"))
        if str(jid) in letters:
            letter_pdf(letters[str(jid)], os.path.join(out, "Tim_Pike_Cover_Letter.pdf"))
        print(out)


if __name__ == "__main__":
    main([int(x) for x in sys.argv[1:]])
