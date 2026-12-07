# Tailoring task (replaces the Bedrock tailor)

Use this procedure for every resume and cover letter. The assistant does the tailoring by hand. Do not call the Bedrock tailor (`tailor_job`, `tailor_local.py`) for applications.

## Sources of truth, in order
1. `resume.json` on portfolio-app main (or a PR branch through `TAILOR_REF`). Every bullet, project and skill is copied word for word. Nothing is reworded.
2. Tim's repos and `docs/architecture-evidence.md` (rows marked Verified). Use these only to propose new resume.json entries in a PR. Never put them straight into a resume.
3. Tim's own statements and saved lessons (cover letter style, confirmed skills, honest years).
If a fact is not in 1, it does not go on the resume. Gaps are reported, never filled.

## Steps
1. Save the job in `data/jobs.db` and the posting text in `data/job-<id>.txt`. The first lines must be `Company:` and `Title:`.
2. Read the whole posting. List its must-haves, its tools and its main problem.
3. Pick from resume.json: a summary variant, bullets per role (strongest match first), up to 2 highlights backed by a chosen bullet or by the highlight's `role` (that role must be on the resume), projects, and 8 to 20 skills.
   Ranking: run `.venv-tailor/bin/python rank_picks.py <id>` first. It scores each role's bullets and each project by how many of their skills (and a project's `keywords`) the posting names, with "Lambda" matching "AWS Lambda". Use it to choose: start each role with its top bullets and pick the top projects unless the posting gives a reason not to. A role or `"projects"` left out of the pick gets the ranking's top 3 bullets or top 2 projects. screen_check warns when a role's top bullet or the top project is left out. Put every bank skill the posting names first. Save the pick in `data/hand-tailored.json`.
   Set `"ref"` to the resume.json branch you build from (`main`, or an open PR branch such as a new confirmed skill).
   If Tim confirms a skill during tailoring, add it to resume.json in a PR and build from that branch.
   Summary variants: `data_engineer` (default), `data_analyst`, `bi_analytics`, `contract_work` (use for contract and part-time roles).
4. List the gaps in the pick under `"gaps"`. Cover every must-have the resume lacks: tools, degrees, years.
   - Essential gap with a close resume skill: add `"bridge": "<resume skill>"`. Name both in one letter sentence, honestly
     ("Snowflake would be new to me. My warehouse SQL work has been in Redshift, and that carries straight over to Snowflake.").
   - Anything else: a `"note"` only. Mark required ones `REQUIRED` and tell Tim. Never claim the gap.
5. Write the cover letter in `data/cover-letters.json`. Use Tim's fixed opening paragraph, one or two proof paragraphs tied to the posting's main problem, any bridge sentences, and Tim's close. The close is exactly: `More about my work is at timpike.dev/r. I look forward to hearing from you.` then `Best,` and `Tim Pike` on their own lines (`timpike.dev/r` is a tracked short link; older letters say plain `timpike.dev`). Use only facts from the resume. Aim for 250 to 400 words.
6. Build, check and deliver in one step: `.venv-tailor/bin/python run_job.py <id>`.
   It runs hand_tailor.py, build_pdf.py and screen_check.py. Only a FAIL blocks delivery. On a Mac it copies
   the .docx and .pdf files to `~/Desktop/resumes/<Company>-<id>/`; on EC2 they stay in `applications/` for
   the Slack upload. Fix every FAIL. Fix WARNs when you can, but they do not block. The headline WARN stays
   when Tim's true title differs.
7. Report to Tim: the check result, the flagged gaps (REQUIRED ones first), the bridges used, and any open PR the build used.

## Kickoff
Tim starts a job by telling the assistant: `Tailor this job: <link or pasted posting>`.

## Where each check comes from
- **Word for word, and the claim checker removes nothing:** Tim's rule that the resume is never rewritten and no claims are added.
- **Headline matches the posting title:** Jobscan found title-matched resumes got 10.6x more interviews. (A WARN, since Tim's title stays truthful.)
- **Every bank skill the posting names is on the resume:** Jobscan on Greenhouse. Its AI ranks applicants by how well they match the posting's terms, and recruiters filter on those terms.
- **8 to 20 skills:** hiring guides (Hireflow, Resumatic) recommend 8 to 20 posting-matched hard skills. This is guidance, not a hard rule.
- **At most about 1.5 pages (about 750 words):** Tim's preference.
- **No em dashes or stock phrases:** Tim's preference.
- **Cover letter 250 to 400 words:** guides from Resume.io and Novoresume. In a ResumeLab survey of 205 HR staff (reported by The Muse), 82% wanted one page or less.
- **Tim's opening and close:** Tim's own edited letters.
- **One column, no tables, nothing in header or footer:** Jobscan. These break ATS parsing.
- **Sounds natural:** no words LLMs overuse (Kobak et al., Science Advances 2025, and Wikipedia's "Signs of AI writing"), no "not X, but Y" lines, no trailing "-ing" explainer clauses (Wikipedia), varied sentence lengths, no three sentences in a row with the same first word. The 0.3 threshold for sentence-length variation is our own heuristic.
- **No semicolons:** Tim's preference.
- **No resume bullet starts with 'I':** industry standard — resume bullets imply first person.
- **At least one quantified bullet:** Jobscan/Zety research — numbers improve interview rates (WARN only).
- **No sentences over 28 words:** Hemingway App — over 28 words is hard to scan (WARN only).
- **No more than 2 passive-voice phrases:** Jobscan/Zety — active voice is stronger in bullets (WARN only).
- **Contact block completeness:** ATS requirement — email, phone, LinkedIn, and GitHub must all be present.
- **Every posting gap is bridged or flagged; bridges name a skill that is on the resume:** Tim's rule (tell him about essential missing items, or note a comparable skill in the cover letter). Bridged gap terms are masked before the claim checker, like company names.
- **Company names with digits** (such as Imagine360) are masked before the claim checker runs, so they don't count as made-up numbers.

## Skill aliases (use these when a posting names the alias)
- `PySpark` → maps to `Spark/EMR cluster management` on the resume; `PySpark` is also now in the bank directly
- `FastAPI` → now in the bank under Web and integrations
- `Databricks` → bridge to `Spark/EMR cluster management`
- `Airflow` / `Dagster` / `Prefect` → bridge to `AWS Step Functions`
- `Snowflake` → bridge to `Amazon Redshift`
- `BigQuery` → bridge to `Athena` or `Amazon Redshift`
- `Azure Data Factory` / `Fivetran` / `Informatica` → bridge to `AWS Glue`
