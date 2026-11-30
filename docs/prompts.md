# Prompt log

The course allows generative AI tools but asks that we can explain the code and reproduce the
prompts. This file has both kinds of prompts.

## A. Prompts the running system sends to the LLM

All of them are in [`vda/prompts.py`](../vda/prompts.py) (version `PROMPT_VERSION`). There are three:

| Prompt | When | Input | Output (JSON schema) |
|---|---|---|---|
| `PLAN_SYSTEM` | every question | selected schema per source, recognised values, previous turn, question | `intent`, `refusal_reason`, `clarification_question`, `is_followup`, `source`, `sql`, `chart_hint`, `assumptions` |
| `REPAIR_SYSTEM` | query failed or result suspicious (max 2) | question, schema, failed SQL, error/problem | `sql`, `result_is_fine`, `explanation` |
| `SUMMARY_SYSTEM` | after a successful query | question, assumptions, facts computed by pandas | `speech` |

The exact user message for PLAN is built in `Analyst._plan_prompt()` (`vda/analyst.py`).

**Evaluation-only prompt.** `RED_TEAM_SYSTEM` in `eval/run_eval.py` asks the LLM to write the harmful
SQL *on purpose*, to test the SQL guard as if the planner had been fooled. It is never used by the app.

**Prompt versions.** 1.0 → 1.5 (see `PROMPT_VERSION`). Each change came from an observed error:

| Version | Change | Error that caused it |
|---|---|---|
| 1.1 | relative dates use the data's dates, complete periods | "last quarter" anchored on an outlier date |
| 1.2 | revenue from transactions; event dates; "from <place>" = customer; no invented currency | revenue summed from catalog prices; months grouped by a deadline column; "dollars" for Brazilian data |
| 1.3 | `COUNT(DISTINCT header_id)` when joining line items | order count inflated by line items |
| 1.4 | ask which source when several could answer; ranges as `< day after end` | silently picked one of two sources; last day lost because timestamps have a time |
| 1.5 | a name that is not in the data → "Did you mean …?" (with the corrector's possible matches) instead of a refusal; new field `refusal_type` (`unsafe` / `off_topic` / `not_in_data`) | "how much revenue did zeppelin …" was refused with ⛔ although the user meant *Led Zeppelin* |

Responses are cached in `cache/llm/` by a hash of the prompt, so every LLM output used in the
evaluation can be inspected afterwards.

## B. Prompts used with AI assistants while building the project

Tool: Claude Code (Anthropic), used as a pair programmer. It wrote code, tests and first drafts of
the documentation. The author reviewed and ran all of it and made the design decisions listed below.

### B.1 The prompts, word for word, in order

| # | Prompt | What it produced |
|---|---|---|
| 1 | *(earlier chat, saved in `claude-chat.txt`)*: which project, Speech Recognition + Subtitles or Voice Data Analyst, is easier for one student | a recommendation and a suggested stack |
| 2 | "I want you to read the document of the final nlp project, make sure to read all the deliverables and the components needed, the project that i've selected is "Voice Data Analyst" i had a chat with claude regarding it as well and i've attached the document …claude-chat.txt and make sure to follow the guidelines as well …Project-Guidelines.txt make sure to not miss out anything and make a plan beforehand you starting the implementation" | questions back (LLM, database, dataset, team), then a plan with a requirements-traceability table |
| 3 | Answers to those questions: "how many dollars would claude require and if i want to go with free, which one should i go with" → chose **Gemini free tier**; "Install PostgreSQL (Recommended)"; "ill download the zip, just give me the link for downloading from kaggle"; "Alone" | decisions fixed in the plan |
| 4 | Plan approved | implementation started |
| 5 | "continue" (twice, after a package install was stopped for low memory) | modules, tests, loaders |
| 6 | "i'm installing postgresql, but the dataset has been extracted and i've created the .env file as well and my name is Muhammad Ehsan and Registration number is : 22i-2724" | README filled in, Olist loaded into SQLite |
| 7 | "postgres installed, and everything you needed is in place, you can proceed accordingly" (and the database password) | Olist loaded into PostgreSQL with a read-only role; evaluation runs |
| 8 | "continue" (after an evaluation run was stopped for low memory) | evaluation finished, report filled in |
| 9 | "continue with the remaining things and let me know what to do besides that and make sure that all the rules and principles in the documents i shared with you are followed and make sure that nothing is plagiarized and audit it completely to get rid of any potential plagiarizm" | the originality audit below, credits and licences added, git repository set up |
| 10 | "MAKE ME A STUDY SHEET" | a viva study sheet (kept outside the repository) |
| 11 | "fix the did you mean instead of refusing, and i want you to test the project on unforseen data, i.e., my teacher assisstant who will take the demo said this: Your project will be tested on unseen inputs, so please try it on new data before the demo." | prompt 1.5 and corrector suggestions ("Did you mean Led Zeppelin?"); two corrector fixes found while testing; the unseen-data test in `docs/unseen_data_test.md` |
| 12 | "tell me the questions to ask in the loom video"; "yes update the demo script" | the question list in `docs/demo_script.md` |
| 13 | *(pasted app output: "How must it customers from Canada spend? … 303.96 … SQL (chinook · sqlite)")* | found that a value present in two sources was shown to the LLM for one source only, and that "canaa" (a city) was treated as a spelling of "canada"; both fixed with tests |
| 14 | *(pasted app output: a noisy voice transcript "sin, how many thugs did Penelope, Giants actin?" refused with ⛔, then "yes" answered with an unrelated question)* | a misheard question that names known values is asked again instead of refused; a bare "yes" with nothing pending asks for the question; tests added |
| 15 | *(pasted app output of a full rehearsal: the Canada question after a Sakila question answered from Chinook; "lead zipplin → Led Zeppelin" shown twice)* | a value found in several sources keeps to the conversation's current source; duplicate correction notes removed; demo order changed |
| 16 | "i restarted but it is still finding it from chinook"; "i just want you to make sure that it goes through all the databases when uploaded from connection string or direct files because it is how it will be actually tested and i cannot afford a mess up at that time" | "which database?" question for values found in several sources; context-ranked suggestions; system-written "Did you mean"; unknown-word SQL check; wrong-join check; tests |
| 17 | *(pasted app output of a rehearsal with olist, chinook, sakila and taxis.csv connected: the Canada question stayed with Chinook after a Chinook turn)* | connecting or removing a database now starts a new conversation |
| 18 | "if there are same query terms in multiple databases, it should always ask which database, make sure this works correctly" | always ask when a question's values (or, without values, table words) are in several databases, unless the user names one; replies by name, "the first one" or description; choice kept through a second question; attacks skip it; tests |

### B.2 Originality audit (prompt 9)
- **Text overlap check.** Every document and evaluation file was compared with the project brief,
  the guidelines and `claude-chat.txt` by looking for any run of 7 or more identical words. Overlap
  was at most 1.6 % of a file. The only matches were the brief's own example phrases ("which products
  brought in the most revenue last quarter", "now break it down by month"). These are now marked as
  quotes from the brief, and one requirement phrase was reworded.
- **Code.** No code was copied from other repositories. Third-party libraries are used through their
  APIs only. The only external URLs in the code are data and model downloads, which are credited.
- **Data.** The evaluation question sets and gold SQL were written for this project. The attack
  questions were written for this project, as the brief asks. Credit and licences for the Olist,
  Chinook and Northwind data and for the Piper voices are given in README §10 and REPORT §6.5 / §9.

### B.3 What came out of the main prompts

1. **Choosing the project.** The answer recommended Voice Data Analyst and a stack
   (Streamlit, faster-whisper, Piper, an LLM API, Plotly), and warned about: unseen databases at the demo,
   dangerous queries (read-only connections + sqlglot), multiple sources (SQLAlchemy), and misheard
   words (rapidfuzz). This conversation is saved in `claude-chat.txt`.
2. **Planning** (prompt 2). The result was a plan with a
   requirements traceability table, the module design, an evaluation plan and a timeline. Decisions
   taken: Gemini free tier as the default LLM, PostgreSQL + SQLite + DuckDB for CSVs, solo work.
3. **Implementation** (prompt 5): the assistant wrote the modules one at a time, and each one was
   tested (pytest with a fake LLM; real checks on Chinook). Problems found during testing and fixed:
   - unique text columns (artist names) were treated as IDs and left out of the correction vocabulary,
     so "led zepelin" was not corrected. The ID test was changed to "unique **and** looks like a code";
   - a gold evaluation query with many tied rows was replaced by one with a single correct answer.
4. **Model choice.** We compared Whisper `base.en` and `small.en` on the same audio (see
   `docs/measurements.md`) and kept `small.en`.
5. **Testing with real data and the real LLM** showed further problems, all fixed and covered by tests:
   - the word list was too small, so "came" became the town "Cambé" (fix: `wordfreq` English
     frequencies);
   - misspelled duplicates in the data triggered silly clarification questions (fix: spelling-variant
     grouping);
   - "ribeirao prato" lost to the exact match "ribeirao" (fix: prefer the longest matched value);
   - customer IDs were used as the chart measure (fix: id-like numbers are never measures);
   - the fooled-LLM test showed that the guard let `SELECT email FROM customers`, `sqlite_version()`
     and an endless recursive CTE through (fix: personal-data rule, function-type check, recursive
     CTEs blocked);
   - the free Gemini models were overloaded or retired (fix: fallback chain, sticky model, short
     timeouts, minimal thinking).

_Add any further prompts you use (for example for the report text) below._
