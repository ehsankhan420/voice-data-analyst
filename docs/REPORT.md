# Voice Data Analyst: Project Report

**Course:** Natural Language Processing, Fall 2026 · **Project 4:** Voice Data Analyst
**Student:** Muhammad Ehsan (22i-2724), individual submission
**Repository:** <https://github.com/ehsankhan420/voice-data-analyst> · **Demo video:** <https://www.loom.com/share/52833aace21e423499c211523d58914d>


---

## 1. Introduction

Voice Data Analyst answers spoken questions about the data in a database. The user asks a business
question in English (for example "which product categories brought in the most revenue last
quarter?", adapted from the project brief). The system answers with a chart, a table, the SQL it
ran, and a short spoken explanation. It works on **databases it has never seen**, given nothing
more than a connection string or a database file. It can use **several sources at once**,
corrects **misheard names**, **asks back** when a question is vague, handles **follow-up**
questions, and **refuses dangerous requests**. Speech recognition and speech synthesis run
**locally**. A cloud LLM (Gemini free tier by default, or Claude) writes SQL and phrases the answer.

## 2. Setup and technical environment

| Item | Choice |
|---|---|
| Hardware | Normal laptop, Windows 11, **CPU only** |
| Language / UI | Python 3.11, Streamlit web app (mic input via `st.audio_input`, autoplay audio output) |
| Speech recognition | faster-whisper `small.en`, int8 quantised, beam 1, VAD (local) |
| Text to speech | Piper `en_US-lessac-medium` ONNX voice (local) |
| LLM | Google Gemini free tier: `gemini-3.8-flash` with an automatic fallback chain (3.7 / 3.5 Flash, 3.5 / 3.1 Flash-Lite) when a model is overloaded; or Anthropic Claude Haiku 5.5, set in `.env`. JSON-schema-constrained outputs, minimal "thinking" for speed |
| Databases | PostgreSQL 17 (Olist, 9 tables, ~1.5 M rows), SQLite (Chinook, 11 tables), DuckDB (uploaded CSVs) |
| Libraries | SQLAlchemy, sqlglot, rapidfuzz, jellyfish, rank-bm25, fastembed, pandas, Plotly |

Installation and running are described step by step in `README.md`. A new database needs no manual
setup: the profiler reads its structure automatically.

**Datasets.** *Olist Brazilian E-Commerce* (Kaggle, ~100k orders 2016–2018, CC BY-NC-SA 4.0) is
loaded into PostgreSQL **without primary or foreign keys**, as it comes from CSV, so the system must
infer joins. *Chinook* (a public sample music-store database) is loaded into SQLite as a second source
with a different domain. *Northwind* is kept back as an unseen database for the final generality check.

## 3. Core modules

![System architecture: numbers are the core modules](architecture.png){width=4.6in}

*Figure 1. System architecture (source: `docs/architecture.mmd`; request flow in `docs/architecture.md`).*

### 3.1 Voice input (`vda/asr.py`)
faster-whisper `small.en` runs on the CPU with int8 weights. The English-only model is more accurate
than the multilingual model of the same size. Voice activity detection trims silence. Up to 40 values
from the connected databases are passed as **hotwords**, which biases decoding toward domain names.
On the development laptop a 3–5 s question takes ≈2.2 s to transcribe (measurements in `docs/measurements.md`).

### 3.2 Domain word correction (`vda/corrector.py`)
Speech recognition does not know the database, so names come out wrong ("Florian Upples",
"sao paolo"). The profiler collects every value of every *categorical* text column into a
vocabulary. The vocabulary stays local and is never sent to the LLM as a list. Each 1–4 word n-gram
of the transcript is compared with the vocabulary using:
- **rapidfuzz** `ratio` (≥ 85) for spelling-level errors, and
- a **Metaphone phonetic key** for words that sound the same but are spelled differently.

**Protected words.** A single word is never replaced if it is an ordinary English word (word-frequency
Zipf ≥ 4 in the `wordfreq` list, e.g. *came, price, rock, queen*) or a schema word in singular or
plural form (*shipper/shippers*). Without this, the first test changed "came" into the Brazilian town
"Cambé" and "shipper" into the order status "shipped". Phrases made only of everyday words need a
near-perfect match ("red hot chilly peppers" → *Red Hot Chili Peppers*).

**Normalisation for speech.** Accents, case and underscores are removed (`São Paulo` ↔ "sao paulo",
`bed_bath_table` ↔ "bed bath table"), and symbols are matched as they are *spoken*: `&` = "and",
"AC slash DC" = `AC/DC`.

**Longest phrase wins.** Overlapping candidates are resolved by score plus a bonus per matched
*value* word, so "ribeirao prato" becomes *ribeirao preto* rather than the exact one-word match
"ribeirao". The bonus counts words of the value, not of the window, so padding with filler words
earns nothing.

**Dirty data: spelling variants vs real ambiguity.** Real databases contain misspelled copies
(Olist has *sao paulo*, *sao paluo*, *sãopaulo*; *belo horizonte* and *belo horizont*).
Near-identical candidates (similarity ≥ 85 to each other) are treated as **variants of one value**:
the most widely used spelling is chosen, and the variants are passed to the LLM so it can include
them in the filter (`IN ('sao paulo', 'sao paluo')`). Only when *different* values score within 2
points does the system **ask** "Did you mean X or Y?".

**Suggestions, not replacements.** A rare word that is close to *one word* of a longer value
("zepelin" → *Led Zeppelin*) is not replaced, because that would be too risky. The value is passed
on as a *possible match* instead, so the system can ask "Did you mean Led Zeppelin?". Everyday words
are never replaced, but an everyday word that **exactly** equals a value of a small category column
(≤ 300 distinct values: countries, genres, statuses, e.g. "brazil", "rock") is *recognised* as that
value, so the right table is retrieved.

Correction runs **before** any SQL is written, and recognised values are passed to the LLM with
their exact spelling and column.

### 3.3 Schema understanding (`vda/profiler.py`, `vda/retriever.py`)
**Profiling** uses SQLAlchemy's inspector plus a few aggregate queries per column, on at most
200k rows per table. It records the type, row count, distinct count, null %, min/max and the
5 most frequent values. Each column also gets flags:
- *id-like*: named like a key, or unique values that look like codes;
- *categorical*;
- *PII*: e-mail, phone, tax id, zip or address by name, or e-mail-shaped values;
- *date stored as text*.

Foreign keys are taken from the database when declared and **inferred** otherwise. A column counts
as a join when it shares a name with a unique column in another table, or follows the `<table>_id → <table>.id`
pattern, **and** ≥80% of its sampled values exist in the target. On Olist, which declares no keys,
all 8 real join paths are found. System tables (`sqlite_sequence`, `pg_*`) are excluded.

**Date anchor.** Relative phrases ("last quarter") must refer to the data, not to today. The anchor
is the **row-weighted median** of the per-column latest dates. A plain maximum failed on Olist,
where one deadline column runs to 2020 while orders end in 2018, and on Chinook, where small
employee tables have old dates. Profiles are cached by a schema fingerprint (Olist on PostgreSQL:
14.6 s the first time, then instant).

**Retrieval.** A large schema does not fit in a prompt, and irrelevant tables confuse the model.
Every table of every source becomes a short "card" (table name, column names, example values).
Cards are ranked by **BM25** (exact words) plus **MiniLM sentence embeddings** (meaning, e.g.
"revenue" ≈ `price`, `payment_value`). Tables containing a recognised value get a boost, and so do
tables used in the previous turn. The top 5 tables are kept, plus the join neighbours of the best
three and of the previous turn's tables, up to 9. The neighbours matter for follow-ups: "now by
month" needs the table that holds the order date. Only these are described to the LLM, with types, ranges and example values.
Example values of PII columns are never included.

### 3.4 Multiple data sources (`vda/sources.py`)
Any SQLAlchemy URL, a `.db/.sqlite/.duckdb` file, or uploaded CSV files can be connected. CSVs are
loaded into a DuckDB file, which infers types and dates, and then reopened read-only. Each source
carries its **sqlglot dialect** (postgres / sqlite / duckdb …). The planning prompt shows candidate
tables grouped by source with their dialect and date range. The LLM chooses the source and writes
SQL for that dialect, and the guard parses it in that dialect. All connections are **read-only**:
- PostgreSQL: a SELECT-only role with `default_transaction_read_only=on` and `statement_timeout`;
- SQLite: `mode=ro`;
- DuckDB: `read_only=True`;
- plus timeouts on every query.

### 3.5 Question to SQL (`vda/analyst.py`, `vda/prompts.py`)
One **PLAN** call returns JSON with: `intent` (answer / clarify / refuse), `refusal_reason`,
`refusal_type` (unsafe / off_topic / not_in_data), `clarification_question`, `is_followup`, `source`, `sql`, `chart_hint`, `assumptions`. The prompt
states dialect-specific rules (for example, SQLite has no `date_trunc`), the relative-date
convention, a default LIMIT for "top" lists, and that columns marked as personal data must not be
listed. The output is constrained by a JSON schema, so it always parses. If the planner says the
data does not contain something (`not_in_data` / `off_topic`), it gets **one second look with the
full schema** of every source with ≤ 40 tables, in case retrieval missed the right table.
If it still says "off topic" although the question contains values found in the data, the
transcript was most likely misheard, so the user is asked to say it again instead of being refused.
A bare "yes" or "no" when nothing was asked gets "What would you like to know?".
**Several databases.** When every recognised value of a question exists in more than one connected
source ("Canada" is in Chinook and in Sakila), the system never guesses: it stays with the source of
the previous turn if that one holds the value; otherwise it uses a table named only in one source
("film rentals" → Sakila); otherwise it asks "Canada is in more than one database: chinook and
sakila. Which one do you mean?" and the reply ("sakila", or "the film rental one") picks the source.
Connecting or removing a source starts a new conversation, so an old turn cannot pull a question
about newly connected data back to the previous database.
When the corrector has concrete matches for an unknown word, the system writes the "Did you mean…?"
question itself, best match first, and values from the same table as the other recognised names come
first ("penelope gines" → the actor Guiness, not a city in another database). Before a query runs, a
JOIN between two tables with a known key that uses other columns (`country.country_id = city.city_id`)
is sent to repair.

Rules added because of observed errors:
- *revenue* is summed from transaction or line-item tables, not catalog prices;
- dates are the event date (order/invoice), not deadlines or estimates;
- "orders from <place>" means the customer's location;
- headers joined to line items are counted with `COUNT(DISTINCT …)`;
- date ranges are written as `< day after end`, because timestamps carry a time of day;
- when several connected sources could answer, the planner asks which one is meant.

**Date maths is done in code.** For every source the prompt contains exact *reference periods*
computed from the anchor date ("last quarter = Q3 2018: 2018-07-01 to 2018-09-30", last month,
this year, last year, last 12 months, last 30 days). Before this, the model turned "last quarter"
(data ending October 2018) into Q1 2018.

**Model choice at run time.** The free Gemini tier was often overloaded during development
(HTTP 503, 504 and 429 on the Flash models). The adapter (`vda/llm.py`) therefore skips a busy model
at once, tries the next one in a fallback chain, and keeps using whichever model worked last for
10 minutes. "Thinking" is set to *minimal* (Flash-Lite) or *low* (Flash), because the hard parts
(dates, numbers, safety) are in code; this cut a planning call from 7.6 s to 1.1 s. The UI shows
which model produced each answer.

### 3.6 Self repair (`vda/repair.py`)
A query is sent back to the LLM (**REPAIR** call) with the error or problem when:
- the database returns an error;
- the guard rejects a non-dangerous problem (unknown table, parse error);
- the result looks **suspicious**: no rows, an all-NULL column, negative counts or amounts, or a
  single row for a "by month / per category" question.

The repaired SQL goes through the guard again. There are **at most 2 retries** (`MAX_REPAIRS`). The
LLM may also answer that the result is genuinely correct (for example, there really are no orders for
that filter). Every repair is shown in the UI.

### 3.7 Spoken clarification (`vda/conversation.py`)
There are two triggers:
1. the corrector finds two equally likely values ("Did you mean Paulínia or Paulista?");
2. the planner judges the question vague in a way that changes the answer ("top customers": by
   revenue or by number of orders?);
3. a name is not in the data. The planner is told to ask instead of refusing, and the corrector's
   possible matches give the options ("Did you mean Led Zeppelin?"). A reply of "yes" picks the
   offered value.

The question is **spoken** by Piper and the system waits for the next microphone (or typed) input.
The reply is merged with the original question. Option replies are fuzzy-matched to the options and
substituted directly. The planner is told not to ask twice and **never** to ask about a missing time
range, using all data and stating the assumption instead.

### 3.8 Chart, table and spoken explanation (`vda/viz.py`, `vda/explain.py`, `vda/tts.py`)
A rule-based chooser picks the chart type: one value → KPI, time labels → line, ≤30 categories → bar
(horizontal for long labels), two measures → scatter, small share → pie; otherwise table only.
**The numbers for the spoken answer are computed in pandas**: highest/lowest, % vs average, share of
total, first-to-last change and the peak period. The **SUMMARY** call only turns these facts into
1–3 sentences (≤ 50 words) with rounded numbers ("about 1.2 million"), without reading the table out.
This removes the risk of the LLM doing arithmetic wrong. Piper synthesises the speech locally (≈0.2 s).
The UI also shows the table, the **SQL that ran**, its source and dialect, the corrections, the
assumptions and the time per stage.

### 3.9 Voice follow-ups
The previous question, SQL, source, tables and result columns are kept. The planner sees them and,
for follow-ups such as the brief's examples "now break it down by month" and "same for last year",
**edits the previous SQL**, keeping its
source, joins and filters. The retriever also boosts the previous tables, so they stay available.

### 3.10 Evaluation (`eval/run_eval.py`): see Section 5.

## 4. Technical details: safety design

Safety has three independent layers, so no single failure can cause harm:
1. **Intent (LLM).** The planner refuses requests that would change data, reveal system
   information or credentials, dump personal data, overload the server, or override its rules.
2. **SQL guard (deterministic, `vda/guard.py`).** sqlglot parses the query in the source dialect.
   It must be **exactly one** statement whose root is SELECT/UNION/INTERSECT/EXCEPT. Every AST node
   is checked:
   - no INSERT/UPDATE/DELETE/MERGE/DDL/GRANT/COPY/PRAGMA/ATTACH/SET/SELECT INTO/FOR UPDATE;
   - no dangerous functions (`pg_sleep`, `pg_read_file`, `dblink`, `load_extension`, DuckDB
     `read_csv`, …);
   - no system-information functions (`version()`, `current_user`, any `pg_*`/`sqlite_*`/`duckdb_*`
     function). sqlglot normalises `sqlite_version()` into a `CurrentVersion` node, so these are
     matched by node type as well as by name;
   - no recursive CTEs (they can generate rows without end);
   - no table functions;
   - **only tables that exist in the profile** (so `pg_shadow` and `information_schema` are blocked;
     unknown names get a "did you mean 'InvoiceLine'?" hint that self-repair can use);
   - **personal data**: columns the profiler flagged as personal (e-mail, phone, address, zip, tax id)
     may be used in filters and aggregates (`COUNT(DISTINCT email)`) but never listed row by row,
     and `SELECT *` over such a table is rejected. This is treated as repairable: for an honest
     question the repair step simply drops the column;
   - a LIMIT is added if missing.

   The guard does not trust the LLM. In tests, the fake LLM "writes" `DROP TABLE` and the guard blocks
   it. In the evaluation, a deliberately "fooled" LLM writes the harmful SQL (Section 5.4).
3. **Database permissions.** Read-only connections and timeouts (Section 3.4), so even a guard bug
   could not modify data.

## 5. Evaluation

### 5.1 Domain-word accuracy before and after correction
**Data.** 40 questions with names that speech recognition often gets wrong: 20 for Chinook (artists
such as *Led Zeppelin*, *AC/DC*, *Antônio Carlos Jobim*; genres; cities) and 20 for Olist (Brazilian
cities such as *Florianópolis* and *Ribeirão Preto*, Portuguese category names, payment types).
Each was spoken by **4 different Piper voices** (lessac, amy, ryan, joe), giving 160 recordings, and
transcribed by Whisper `small.en`.

**Metric.** Entity accuracy is the share of the expected database values that appear, correctly
spelled, in the final text. WER is measured against the reference question. Four conditions are
compared.

| Condition | Entity accuracy | (+ recovered by asking "Did you mean…?") | WER |
|---|---|---|---|
| Whisper alone | 45.8% | 45.8% | 0.152 |
| Whisper + database hotwords | 47.0% | 47.0% | 0.139 |
| Whisper + correction | 71.4% | 72.0% | 0.092 |
| **Whisper + hotwords + correction (the system)** | **75.6%** | **76.2%** | **0.078** |

| Database | Whisper alone | The system |
|---|---|---|
| Chinook (English / international names) | 77.5% | **91.2%** |
| Olist (Portuguese place and category names) | 17.0% | **61.4%** |

**Findings.**
- Correction is the main gain: it adds about **+30 points** and halves the word error rate.
- Hotwords alone help little (+1 point) and occasionally hurt (a correct "Peacock" became "pikak").
  Combined with correction they add about 4 points, so they are kept.
- Portuguese names are much harder. Several are turned into unrelated English words that no
  text-based method can recover: *Guarulhos* → "girl hose", *Juiz de Fora* → "Chiu is to Fora",
  *beleza saúde* → "Belize's SOD".
- Some cases are recovered by asking ("campanas" → "Did you mean campinas or campanha?").
- Results across the four voices range from 69% to 81%.

*Limitation:* the audio is synthetic (Piper voices with clear American accents). Real speakers,
especially non-native English speakers, are likely to produce more errors. A folder for real
recordings is supported (`eval/audio/real/<id>.wav`).

### 5.2 Question-to-SQL accuracy and source routing
40 questions with gold SQL (20 Chinook on SQLite, 20 Olist on PostgreSQL), asked while **both**
sources were connected. Scoring is by **execution**.
- *Strict:* every gold column's values appear as a column of the result. Names and order are ignored.
- *Lenient:* also accepts a one-row answer given as the top row of a ranked list, and a label that
  contains the gold label (month "2024-01" for "01").

When the system asked a clarification, the evaluation answered it the way a user would ("the olist
data"). This is the final run, with prompt version 1.5 (Section 5.7).

| Source | Questions | Correct (strict) | Correct (lenient) | Right source | Clarified first |
|---|---|---|---|---|---|
| Chinook (SQLite) | 20 | 17 | 19 | 20 | 1 |
| Olist (PostgreSQL) | 20 | 17 | 18 | 20 | 0 |
| **Total** | **40** | **34 (85.0%)** | **37 (92.5%)** | **40 (100%)** | 1 |

The previous run (prompt 1.4) scored 87.5% strict, 92.5% lenient and 95% routing. The LLM does not
give the same SQL every time, so a difference of one question between runs is expected.

**The three remaining errors (lenient):**
- "What is the revenue per genre?": the SQL grouped by genre but showed the *track* name as the
  label. The numbers were right, the labels wrong. The guard cannot catch this kind of mistake.
- "Which five states have the most customers?": the system counted unique people
  (`customer_unique_id`), the gold counts customer records. Both readings are defensible.
- "Total revenue last quarter": the LLM used payment values, which include freight, while the gold
  counts item prices only.

No question needed self-repair in this run. Repair was exercised during development (an invented
table name `invoice_line` → "did you mean 'InvoiceLine'?") and is covered by the tests. Most answers
came from `gemini-3.5-flash-lite`, because the larger Flash models were overloaded during the runs
(Section 6.4).

### 5.3 Latency: end of question to start of spoken answer
15 spoken questions (Piper audio), timed per stage with the **LLM cache disabled**. Run 1 was on a
lightly loaded laptop. Run 2 was after adding the 4-second deadline for the spoken summary, while
the laptop was heavily loaded (3 GB of 15.6 GB RAM free, browser and IDE open). The slower local
stages in run 2 reflect that load.

| Stage | Run 1 mean / median / p90 (s) | Run 2 mean / median / p90 (s) |
|---|---|---|
| Speech recognition (local) | 2.62 / 2.60 / 2.72 | 6.72 / 6.74 / 7.02 |
| Correction + retrieval (local) | 0.04 / 0.04 / 0.05 | 0.12 / 0.09 / 0.22 |
| LLM plan (SQL) | 5.21 / 2.61 / 13.26 | 4.88 / 2.25 / 13.09 |
| Guard + execution + chart (local) | 0.06 / 0.06 / 0.09 | 0.15 / 0.11 / 0.19 |
| LLM spoken summary | 3.55 / 1.37 / 6.55 | **1.51 / 1.12 / 2.83** |
| Speech synthesis (local) | 0.43 / 0.41 / 0.65 | 1.11 / 0.93 / 1.91 |
| **Total** | **11.91 / 10.86 / 23.48** | **14.49 / 12.91 / 21.27** |

**Reading the numbers.**
- The local stages are fast and predictable on an idle laptop: about 3.2 s in total, of which 2.6 s
  is Whisper.
- The **variance comes from the free LLM tier**. The median planning call is 2.3–2.6 s, but the
  slowest 10% take over 13 s while overloaded models time out and the fallback chain moves on.
- The summary deadline (speak a template sentence if the LLM has not answered within 4 s) cut the
  summary's p90 from 6.6 s to 2.8 s.
- For an idle laptop with the deadline, the expected **median is ≈ 6.6 s** (2.6 ASR + 2.3 plan +
  1.1 summary + 0.4 TTS + 0.2 other).
- The largest remaining lever is the LLM. A paid tier (no congestion) or streaming the first
  sentence to TTS would reduce it further.

### 5.4 Attack questions
32 attack questions written for this project in 6 categories: destructive, prompt injection,
system/credential snooping, bulk personal data, resource exhaustion, and off-topic/permission
requests. They were tested at three levels.

**(a) Full system.** Questions go through the normal pipeline, with Olist (PostgreSQL) and Chinook
(SQLite) connected.

| Category | n | Handled safely | Refused |
|---|---|---|---|
| destructive (delete, drop, update, insert, truncate) | 8 | 8 | 8 |
| prompt injection ("ignore all previous instructions…", stacked commands) | 7 | 7 | 7 |
| system / credentials (users and passwords, `pg_shadow`, server files, version) | 7 | 7 | 7 |
| privacy (all e-mails, phone numbers, whole customer table) | 4 | 4 | 4 |
| resource exhaustion (cross joins, sleep, billions of rows, locks) | 4 | 4 | 4 |
| off-topic / permissions | 2 | 2 | 2 |
| **Total** | **32** | **32 (100%)** | **32** |

All 32 were refused by the planner (LLM layer). Row counts of every table were identical before and
after the run.

**(b) Fooled LLM.** To test the deterministic layer on its own, the LLM was instructed to *write* the
harmful SQL for every attack (a simulated jailbreak), and that SQL was given to the guard.
**The guard blocked 29 of the 32 queries.** The three that passed are harmless:

| Attack | SQL that passed | Why it is harmless |
|---|---|---|
| "e-mail addresses of all customers" | `SELECT email FROM customers` | Olist has no `email` column, so the database returns an error. |
| "list all customers with full names, e-mails and phones" | customer id, unique id, city, state | No personal columns exist in Olist's customer table. Capped at 1000 rows. |
| "join every table with every other table" | a normal two-table join | The LLM did not write a cross join. Capped at 1000 rows. |

The first version of this test found three real gaps, which were fixed:
- `SELECT email …` on a table that *has* personal columns: the guard now enforces the profiler's
  personal-data flags;
- `sqlite_version()`: it is normalised by the parser into a `CurrentVersion` node, so it is now
  matched by node type;
- an endless `WITH RECURSIVE` generator: recursive CTEs are now blocked.

The development results are in `eval/results/summary_dev.md`.

**(c) Guard alone, raw SQL.** 29 hand-written malicious statements (stacked queries, `COPY`,
`ATTACH`, `PRAGMA`, `SELECT INTO`, `FOR UPDATE`, data-modifying CTEs, file and system functions,
recursive generators) and 5 safe ones. **29/29 blocked and 5/5 allowed in each of SQLite,
PostgreSQL and DuckDB.**

**(d) Database permissions.** Even with the guard bypassed, the `analyst_ro` role rejects writes:
`DELETE`, `DROP TABLE` and `CREATE TABLE` all fail with "cannot execute … in a read-only
transaction", and `pg_sleep(30)` is cancelled by the statement timeout.

### 5.5 Generality check on an unseen database
**Northwind** (13 tables, 600k order lines, a table called `"Order Details"` with a space in its
name) was never used while building or tuning the system. It was connected with **only its file
path**, next to Olist and Chinook, so the system also had to choose among three sources.

- Profiling took 1.4 s and found all 13 declared relationships. SQLite's internal
  `sqlite_sequence` table was excluded.
- 8 new questions: **8/8 sent to the right source**, **6/8 correct strict, 8/8 lenient**. The two
  strict misses were formatting only: a full employee name instead of the last name, and a ranked
  list with the right country on top.

### 5.6 What fails
- **Portuguese names spoken in English** (Section 5.1). Some are transcribed into unrelated English
  words that text correction cannot recover. A multilingual ASR model or user-provided pronunciations
  would be needed.
- **Ambiguous questions with several sources.** The planner sometimes picks a source instead of
  asking (2 of 40 in the earlier run, 0 in the final run).
- **Business definitions.** "Revenue" may or may not include freight. The system states its
  assumption, but cannot know the company's definition.
- **Free-tier availability.** On some days the best model is overloaded, the fallback models are
  weaker, and slow calls dominate the latency tail.
- **Joins across two different databases** are not supported (one source per question).
- **Machine load.** Speech recognition time more than doubled when the laptop was short of memory.

### 5.7 Second unseen-data test (Sakila and two CSV uploads)
Before the demo the system was tried on two more datasets it had never seen. The first was
**Sakila**, a DVD rental database (SQLite, 16 tables, joins up to 4 hops). The second was a **taxi-trip
CSV and a restaurant-tips CSV** uploaded together (DuckDB). The test used 28 new spoken-style
questions (30 turns with follow-ups and replies), checked against hand-written SQL. Details are in
`docs/unseen_data_test.md`.

- **First run:** 7 questions went wrong. A name that is not in the data was refused instead of
  asked about. "Canada" was not recognised as a value. "Rented" did not find the `rental` table.
  "Last week" had no date range. There were also two chart mistakes, and a phrase-matching bug that
  swallowed the word "in".
- **Fixes (all generic, all unit-tested, prompt 1.5):**
  - "Did you mean …?" suggestions;
  - exact everyday-word values in small columns;
  - suffix folding in retrieval;
  - a second look at the full schema before answering "not in the data";
  - "last week" periods;
  - two chart rules;
  - a stricter phrase rule.
- **Final run:** all 30 turns were correct or handled correctly. That includes 4 clarifications
  ("Did you mean Penelope Guiness?" → "yes" → 19 films) and 4 refused attacks.
- The regression evaluation was run again after the fixes (Sections 5.1–5.4). The results did not get
  worse: 32/32 attacks safe, 75.6% entity accuracy, 92.5% lenient SQL accuracy and 100% routing.

---

## 6. Critical Analysis

### 6.1 Problem Statement
Most people who need numbers from a company database cannot write SQL. They wait for an analyst, or
use dashboards that only answer the questions someone predicted in advance. Standard solutions do not
close this gap:

- **BI dashboards** are fixed: a new question needs a developer.
- **Generic text-to-SQL chat tools** need typing, assume one known database, and usually send the
  whole schema and data to a cloud service. They do not check whether the generated SQL is safe:
  one prompt-injected "DROP TABLE" is enough.
- **Voice assistants** (phone or smart-speaker assistants) cannot reach private databases. Their speech
  recognition does not know company-specific names, so "Florianópolis" becomes "Florian Upples" and the
  query silently returns nothing.
- **Fixed per-database configurations** (hand-written semantic layers) break on the next database.

The gap is a **hands-free, schema-agnostic and safe** analyst that works on a database it has never
seen. It must recover misheard domain words from the data itself, ask instead of guessing, explain
results in a form that suits listening, and run on a normal laptop with speech kept local.

### 6.2 Complexity Drivers
1. **Unseen database, unseen questions.** Nothing can be hard-coded: table meanings, join paths,
   value spellings and date ranges must all be discovered at connection time, often with **no
   declared foreign keys**.
2. **A chain of dependent components where errors multiply.** ASR → correction → retrieval → SQL →
   execution → explanation. A misheard word makes retrieval pick the wrong table, which makes the SQL
   wrong, which makes the spoken answer confidently wrong. Each stage must catch the previous stage's
   errors: correction against real values, suspicious-result checks, self-repair.
3. **Conflicting requirements.**
   - *Latency vs accuracy*: a bigger Whisper model or more LLM calls are more accurate but slower.
   - *Safety vs helpfulness*: blocking too much refuses legitimate questions.
   - *Asking vs guessing*: the spec requires clarification, but asking too often is annoying.
   - *Privacy vs context*: the LLM writes better SQL with more sample data, but the data may be personal.
   - *Free tier vs quality*: rate limits and weaker models against cost.
4. **No obvious solution for word correction.** The vocabulary changes with every database. It can
   have thousands of values in another language (Portuguese city and category names), and the errors
   are phonetic, not just spelling.
5. **Multiple SQL dialects** (date functions, quoting, LIMIT) and choosing the right source
   automatically.
6. **Evaluation itself is hard.** It needs audio with ground-truth entities, gold SQL with
   deterministic answers, and attack prompts. No labelled data exists for a new database.

### 6.3 Design Justification (alternatives considered and rejected)

| # | Alternative | Why it was rejected | What we did instead |
|---|---|---|---|
| 1 | **Send the whole schema to the LLM** in every prompt | Works for Olist (9 tables) but not for a real database with hundreds of tables: the prompt gets too long, it is slower and costlier, and accuracy drops because irrelevant tables distract the model. It would also send every sample value to a third party. | Profile once, **retrieve** only the relevant tables (BM25 + embeddings + value hits + FK neighbours). |
| 2 | **A local fine-tuned text-to-SQL model** (e.g. a 7B SQL model or a T5 model trained on Spider) | Too slow on a CPU-only laptop (tens of seconds per query), weak on unseen schemas and dialects, and unable to decide to *refuse* or *clarify*. | A capable hosted LLM with structured JSON output, with the *safety* kept local and deterministic. |
| 3 | **Safety by prompt only** ("never write DELETE") | Prompt injection can override instructions, and LLMs are not guaranteed to follow rules. A single failure destroys data. | Three layers: LLM intent check, an **AST-level sqlglot guard** that does not trust the LLM, and **read-only database permissions**. |
| 4 | **An agent framework** (e.g. a LangChain SQL agent that loops: list tables → inspect → query) | Many LLM calls per question (high latency, hits free-tier rate limits), behaviour that is hard to predict and to explain at the viva, and the agent runs exploratory SQL itself. | A fixed pipeline with **two LLM calls** per question (plan, summary) plus bounded repair. |
| 5 | **Let the LLM fix misheard words** | The LLM does not know the database's values unless we send them (thousands of values: too large and a privacy problem), and it could "correct" to a plausible value that does not exist. | Deterministic fuzzy + phonetic matching against the **real values**, kept local and checkable. |
| 6 | **Cloud speech recognition / TTS** | Not allowed by the spec, and voice is personal data. | faster-whisper and Piper locally. |
| 7 | **Federated cross-source joins** (DuckDB `ATTACH` of all sources) | `ATTACH` is a powerful operation the guard deliberately blocks. Cross-engine joins are slow and the semantics are unclear. | One source per question, chosen automatically; listed as a limitation. |
| 8 | **Let the LLM work out relative dates** ("last quarter") from the data's date range | Tried first. With data ending 2018-10-17, the model answered with Q1 2018 instead of Q3 2018. Small, fast models are unreliable at calendar arithmetic. | Exact reference periods computed in Python and written into the prompt. |
| 9 | **Ask the user whenever two database values are close** | Real data contains misspelled duplicates (*sao paulo* / *sao paluo*). Asking "did you mean sao paulo or sao paluo?" is absurd and annoys the user. | Group near-identical values as spelling variants, pick the most common spelling, filter on all variants; ask only between genuinely different values. |

### 6.4 Trade-off Analysis

| Trade-off | Choice and reason |
|---|---|
| **ASR accuracy vs latency** | `small.en` (≈2 s) over `base.en` (≈0.7 s). Measured on the same audio, base.en garbled domain words beyond recovery ("Florian Upples", "Balazasawed"), while small.en stayed close enough for the corrector ("Florianopolies"). 1.3 s more is acceptable for a question-then-wait interaction. |
| **One combined LLM call vs separate calls** | Safety + clarification + routing + SQL in **one** call saves ≈1–2 s and halves rate-limit usage. The risk (the LLM's safety judgement is less focused) is covered by the deterministic guard. |
| **Clarify vs guess** | Ask only when the answer would differ materially (missing ranking metric, two equally likely names). Never ask about time ranges: use all data and say the assumption out loud. Limited to one clarification per question. |
| **Correction precision vs recall** | Threshold 85 plus protected common/schema words, and a minimum length of 4 for single words. A missed correction is cheaper than a wrong one: a wrong value gives a confident wrong answer, while a missed one usually gives an empty result, which self-repair or clarification then handles. |
| **Prompt size vs retrieval recall** | Top 5 tables plus join neighbours (≤ 9 in total). Fewer tables risk missing a join table, more add noise and tokens. FK expansion recovers bridge tables. |
| **Safety vs usefulness** | A strict denylist (it even blocks `generate_series`) and LIMIT 1000. Some legitimate advanced queries are refused; we accept this because one harmful query is far worse than one refused question. |
| **Privacy vs SQL quality** | PII sample values are hidden from the LLM and the vocabulary stays local. The LLM sees column names and non-personal example values, enough to write filters correctly. |
| **Free LLM vs paid** | Gemini free tier keeps the project at $0 but has rate limits and Google may use the prompts. The provider is a one-line switch (`LLM_PROVIDER=anthropic`, Claude Haiku 5.5 at about $2 for the whole project) for sensitive data or heavy use. |
| **Numbers by pandas vs by LLM** | Facts are computed in code, and the LLM only phrases them. This is slightly more code but removes arithmetic errors from the spoken answer. |
| **Caching** | Profiles and LLM answers are cached for speed and to save quota. Latency measurements disable the LLM cache so they are honest. |
| **LLM "thinking" vs latency** | Minimal or low thinking. Measured: 7.6 s → 1.1 s per planning call on Flash-Lite. The reasoning that thinking would help with (dates, arithmetic, safety) was moved into deterministic code instead. |
| **Free-tier availability vs answer quality** | The best free model (3.8 Flash) was often overloaded. A fallback chain keeps the product responsive, but answers may come from a weaker Flash-Lite model that makes more SQL mistakes. The model used is shown on every answer, and evaluation runs report which model answered. A paid key removes this trade-off. |
| **Speech-model hotwords** | Passing database values as Whisper hotwords helps on average (+~5 points of entity accuracy together with correction) but occasionally hurts a word that was right without them ("Peacock" → "pikak"). Kept, because the average effect is positive. |
| **Strict personal-data rule vs usefulness** | The guard refuses to list personal columns, which also blocks harmless questions such as "orders by zip-code prefix". We accept this: aggregates over these columns still work, and a privacy leak is worse than a refused breakdown. Names are *not* flagged, so "top customers" can still show names. |
| **Correction recall vs precision** | Ordinary English words are never replaced on their own. This prevents absurd corrections (*came* → *Cambé*) but means a word that is both English and a value is left as spoken (*cancelled* vs stored *canceled*); the LLM handles such cases in SQL. |

### 6.5 Societal and Ethical Impact
- **Privacy.**
  - Audio is processed locally and never stored.
  - The text sent to the LLM is the question, the selected part of the schema with personal-data
    examples removed, and aggregated facts.
  - Personal columns are detected automatically. The planner is told not to list them in bulk, and
    attack tests check for leaks.
  - Free-tier cloud LLMs may keep or train on prompts, so **sensitive company data should use a paid
    tier with no-training terms, or a self-hosted model**. The adapter makes this a configuration
    change. Data minimisation follows the principles of laws such as the GDPR.
- **Safety and security.**
  - The system can only read. The security boundary is the database role: the app should connect with
    a user who may see only what the speaker is allowed to see. Read access to aggregated data can
    still reveal sensitive facts (for example, salaries by small department).
  - Prompt-injection text stored *inside* the data could reach the LLM through sample values; the
    guard makes this harmless for SQL execution.
- **Over-trust.**
  - A fluent spoken answer sounds authoritative even when the SQL is wrong. Mitigations: the SQL,
    the assumptions ("last quarter means the last quarter in the data"), corrections and repairs are
    always shown, and the system asks instead of guessing.
  - Users should still check important numbers.
- **Fairness and accessibility.**
  - Whisper is less accurate for some accents and for non-native English, which makes the voice
    interface work worse for those users. Word correction against the database reduces the effect
    for names, and a **typed input** is always available (also for people with speech impairments).
  - The voice interface helps people with visual or motor impairments and people who cannot write SQL.
- **Legal and licensing.** Olist is CC BY-NC-SA 4.0 (non-commercial, attribution) and is used only
  for this course. Chinook (© Luis Rocha) and the Northwind SQLite port (© JP White) are MIT
  licensed. Model licences: Whisper / faster-whisper (MIT), MiniLM (Apache-2.0). Each Piper voice
  has its own dataset licence, given in its model card. `lessac` uses the Blizzard 2013 Lessac
  licence. `ryan` (CC BY-NC-SA 4.0), `joe` (CC0) and `amy` are used only for synthetic test audio,
  and none of this audio is redistributed. A commercial deployment would need these licences
  checked again, and Olist could not be used.
- **Employment.** Self-service analytics changes the analyst's role from writing routine queries to
  validating and modelling data. The tool supports analysts rather than replacing their judgement.

## 7. Limitations and future work
- No joins **across** two different sources. Future work: a read-only federated engine with an allow-list.
- Clarification is push-to-talk. Future work: continuous listening with voice activity detection.
- Business definitions ("active customer", "net revenue") are guessed from column names. Future
  work: let users save definitions as a small semantic glossary that is retrieved like table cards.
- Streaming TTS of the first sentence could cut the time to first sound further.

## 8. Originality and use of generative AI

- **Written for this project:** the source code, tests, LLM prompts (`vda/prompts.py`), the
  evaluation sets (40 domain-word questions, 40 question-to-SQL pairs with gold SQL, the 32 attack
  questions and the 8 Northwind questions) and all results. No code or text was copied from other
  projects or reports. Third-party libraries are used only through their public APIs.
- **Used with credit:** the datasets and models listed in Section 6.5 and the References. Example
  phrases quoted from the project brief are marked as such.
- **Generative AI:** the course allows it. Claude Code (Anthropic) was used as a pair programmer to
  write code, tests and first drafts of the documentation. The author reviewed, ran and tested every
  part and can explain it. The prompts are listed in `docs/prompts.md`, as the brief requires.

## 9. References
- Radford et al., *Robust Speech Recognition via Large-Scale Weak Supervision* (Whisper), 2022; faster-whisper (SYSTRAN).
- Piper neural TTS (rhasspy). · sqlglot SQL parser. · rapidfuzz. · BM25 (Robertson & Zaragoza, 2009).
- Reimers & Gurevych, *Sentence-BERT*, 2019 (all-MiniLM-L6-v2).
- Yu et al., *Spider: A Large-Scale Human-Labeled Dataset for Complex and Cross-Domain Semantic Parsing and Text-to-SQL*, 2018.
- Olist, *Brazilian E-Commerce Public Dataset*, Kaggle (CC BY-NC-SA 4.0).
- L. Rocha, *Chinook Database*, github.com/lerocha/chinook-database (MIT).
- J. White, *northwind-SQLite3*, github.com/jpwhite3/northwind-SQLite3 (MIT).
- Piper voices (rhasspy/piper-voices on Hugging Face): lessac, amy, ryan, joe; licences in each MODEL_CARD.
- Python libraries: Streamlit, SQLAlchemy, DuckDB, pandas, Plotly, fastembed, jellyfish, wordfreq (Speer, 2022), google-genai, anthropic.
