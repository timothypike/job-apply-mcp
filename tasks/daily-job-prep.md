# Task: Daily job prep (safe mode)

## Goal
Prepare 3-5 tailored LinkedIn job applications for Tim, fill each form, and stop before Submit.
Tim approves each one. Finish with a short report.

## Inputs
- MCP server `job-apply` (tools: fetch_job_emails, list_jobs, next_jobs, get_job, update_job_details,
  tailor_job, save_tailored, set_status, approve_job, answer_lookup, answer_save, answer_list,
  pending_questions, clear_pending, daily_report).
- Gmail (read-only OAuth token in `/Users/timpike/.kiro/crew/workspace/job-apply-mcp/data/token.json`).
- Tailor API on timpike.dev, called only through `tailor_job` (token comes from the vault).
- Browser tool for LinkedIn. Tim signs in himself.

## Hard rules
- Never click Submit, Apply, or Send. Stop on the last review screen and set status `filled`.
- Never type a password, code, or CAPTCHA. Use the browser `ask` op or ask Tim to take over.
- Every form answer comes from `answer_lookup`. If it says found=false, leave the field empty,
  note the question, and move on. Never guess.
- Never call `approve_job` unless Tim said yes in chat for that job id.
- Max 5 jobs per day (`next_jobs` enforces the cap).
- Plain text report with bullets. No Markdown tables.

## Steps
1. **Check setup.** Call `list_jobs(limit=1)`. If the job-apply tools are missing, stop and tell Tim
   to enable the `job-apply` server under MCP Servers, then start a new chat.
2. **Find jobs.** Call `fetch_job_emails(days=2)`. Note how many new jobs were saved.
3. **Pick jobs.** Call `next_jobs(n=5)`. For each, open the LinkedIn page in the browser.
   Read the title, company, location and full description. Call `update_job_details`.
   Skip (set_status `skipped` with a reason) if it is clearly not a data, analytics, BI or
   data/AI engineering role, needs clearance, or is not Easy Apply / has no reachable form.
   Pull more with `next_jobs` until 3-5 good jobs are kept or the list runs out.
4. **Tailor.** For each kept job call `tailor_job(job_id, job_description=<full posting text>)`.
   On `job_fetch_failed` retry once with the text. On 429 or 5xx, mark `failed` with the error
   and continue.
5. **Fill the form.** Open Easy Apply. For each question call `answer_lookup(question, job_id)` and
   fill only found answers. Upload or paste the tailored resume/cover letter where asked.
   Stop on the final review screen. Take one screenshot. Call `set_status(job_id, "filled", notes)`
   with any unanswered questions in the notes.
6. **Report.** Call `daily_report()` and `pending_questions()`. Send Tim:
   - jobs filled and waiting for his OK (id, title, company, link)
   - jobs skipped or failed, with a reason
   - new questions he must answer for the answer bank
7. **Approve and submit (only with Tim).** When Tim says yes for a job id: call
   `approve_job(job_id, "<his words>")`, return to that form, click Submit once,
   then `set_status(job_id, "submitted")`.
8. **Grow the answer bank.** For each answer Tim gives, call `answer_save(question, answer, "user")`
   and `clear_pending(question)`.

## Done when
- 3-5 jobs are `filled` (or every candidate is skipped/failed with a reason), and
- the report is sent, and
- no Submit was clicked without Tim's approval.

## Stop and ask Tim if
- LinkedIn or Gmail needs a sign-in.
- The tailor API returns 401 (token missing or wrong).
- A page asks for anything not in the answer bank that blocks moving forward.
