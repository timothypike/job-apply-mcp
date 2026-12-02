# Task: Slack-triggered job tailor

## Goal
Watch a Slack channel for job links or pasted postings.
For each new message, run the full TAILORING.md procedure and return the
finished resume (.docx + .pdf) and cover letter (.docx + .pdf) to Slack as file attachments.

## Trigger
A cron wakes every 15 minutes and calls this task via the script
`/Users/timpike/.kiro/crew/workspace/job-apply-mcp/tasks/slack_tailor_cron.py`.
The script reads new messages from the Slack channel, skips ones already processed,
and spawns this task once per new job message.

## Slack config (set once, stored in cron env)
- SLACK_CHANNEL: the channel name where Tim posts job links (e.g. `job-queue`)
- SLACK_BOT_TOKEN: Slack bot OAuth token (stored as a cron secret, not in env)
- OUTPUT_CHANNEL: same channel, reply in thread to the original message

## Inputs per run
- `job_url`: the URL or pasted text from the Slack message
- `slack_thread_ts`: the timestamp of the original message, for thread replies
- `slack_channel_id`: the channel ID to post files back to

## Hard rules (same as TAILORING.md, plus Slack-specific)
- Never submit an application. This task tailors and delivers only.
- Never store the Slack bot token in a file. Use cron secrets only.
- If the posting page returns no content (JS-rendered), try web_fetch once.
  If still empty, reply to the thread: "Could not read that posting — paste the full text."
- If any screen_check.py FAIL remains after one fix attempt, do not deliver the files.
  Reply to the thread with the FAIL lines so Tim can decide.
- Headline WARN is allowed (Tim's title differs from posting title). Deliver anyway.
- One job per Slack message. If a message has multiple URLs, process only the first.

## Steps
1. **Fetch the posting.** web_fetch the job_url. Extract: company, title, location,
   employment type, pay range, full description text.

2. **Assign an ID.** Insert a row into data/jobs.db:
   `INSERT INTO jobs (url, company, title, status) VALUES (?, ?, ?, 'new')`
   Use the returned rowid as <job_id>.
   Save the full posting text to `data/job-<job_id>.txt` with Company: and Title: on lines 1-2.

3. **Hand-tailor (follow TAILORING.md steps 2–5 exactly).**
   - Read the posting. List must-haves, tools, main problem.
   - Pick from resume.json (branch: main unless an open PR adds a confirmed skill).
   - Save picks to data/hand-tailored.json (include "ref" and "gaps").
   - Write the cover letter to data/cover-letters.json using Tim's fixed opening and close.

4. **Build and check.**
   Run: `.venv-tailor/bin/python run_job.py <job_id>`
   If FAIL lines remain after one correction pass, skip delivery (see hard rules).

5. **Deliver to Slack.**
   The output files are in:
   `~/Desktop/resumes/<Company>-<job_id>/`
   Upload all four files (.docx resume, .pdf resume, .docx cover letter, .pdf cover letter)
   as a Slack thread reply to slack_thread_ts in slack_channel_id.
   Include a plain-text summary:
   ```
   #<job_id> <Company> — <Title>
   Pay target: <ask amount or 'not posted'>
   Gaps (REQUIRED): <list or 'none'>
   Gaps (nice to have): <list or 'none'>
   Files: resume + cover letter attached (docx + pdf)
   ```

6. **Mark done.**
   Update jobs.db: `UPDATE jobs SET status='tailored' WHERE id=<job_id>`
   This prevents the cron from reprocessing the same message.

## Done when
- Four files are uploaded to Slack as a thread reply, AND
- jobs.db status is `tailored`, AND
- the screen_check summary shows no FAIL (headline WARN is OK).

## Error replies (send to Slack thread)
- Posting unreadable: "Could not read that posting — paste the full text and I'll tailor it."
- screen_check FAIL: "Build check failed for #<id>. FAIL lines: <lines>. Reply with a fix or skip."
- Missing resume.json branch: "resume.json branch <ref> not found. Using main."
