# Voice Data Analyst: Project Report

**Course:** Natural Language Processing, Fall 2026 · **Project 4:** Voice Data Analyst
**Student:** Muhammad Ehsan (22i-2724), individual submission
**Repository:** <https://github.com/ehsankhan420/voice-data-analyst> · **Demo video:** <https://www.loom.com/share/52833aace21e423499c211523d58914d>


---

## 1. Introduction

Voice Data Analyst answers spoken business questions about a database. The user asks a question in
English (for example "which product categories brought in the most revenue last quarter?", adapted
from the project brief) and gets back a **chart**, a **table**, the **SQL** that ran and a short
**spoken explanation**.

- It works on **databases it has never seen**, from only a connection string or a file.
- It can use **several sources at once** and asks which one is meant when a question fits more than one.
- It corrects **misheard names**, **asks back** when a question is vague, and handles **follow-ups**.
- It **refuses dangerous requests**; every query is read-only.
- Speech recognition and speech output run **locally**. A cloud LLM (Gemini free tier, or Claude)
  only writes the SQL and words the answer.

## 2. Setup and technical environment

| Item | Choice |
|---|---|
| Hardware | Normal laptop, Windows 11, **CPU only** |
| Language / UI | Python 3.11, Streamlit web app (microphone input, audio played automatically) |
| Speech recognition | faster-whisper `small.en`, int8, beam 1, voice activity detection (local) |
| Text to speech | Piper `en_US-lessac-medium` (local) |
| LLM | Gemini free tier (`gemini-3.8-flash`, falling back to 3.7 / 3.5 Flash and Flash-Lite when overloaded), or Claude Haiku 5.5 set in `.env`. JSON-schema outputs, minimal "thinking" |
| Databases | PostgreSQL 17 (Olist), SQLite (Chinook), DuckDB (uploaded CSVs) |
| Libraries | SQLAlchemy, sqlglot, rapidfuzz, jellyfish, wordfreq, rank-bm25, fastembed, pandas, Plotly |

| Dataset | Domain | Engine | Role |
|---|---|---|---|
| **Olist** (Kaggle, CC BY-NC-SA 4.0) | Brazilian e-commerce, ~100k orders | PostgreSQL, 9 tables, ~1.5 M rows | Main source; loaded **without keys**, so joins must be inferred |
| **Chinook** | Music store | SQLite, 11 tables | Second source, different domain |
| **Northwind**, **Sakila**, taxi + tips CSVs | Trading, DVD rental, taxis | SQLite / CSV upload | Kept back as **unseen** data for the generality tests |

Installation is described step by step in `README.md`. A new database needs no manual setup.

## 3. Core modules

![System architecture: numbers are the core modules](architecture.png){width=4.6in}

*Figure 1. System architecture (source: `docs/architecture.mmd`; request flow in `docs/architecture.md`).*

| # | Module (brief) | What was built | Main file |
|---|---|---|---|
| 1 | Voice input | Whisper `small.en` on CPU, database values as hotwords | `vda/asr.py` |
| 2 | Domain word correction | Fuzzy + phonetic match against the real values of the database | `vda/corrector.py` |
| 3 | Schema understanding | Automatic profiling, inferred joins, table retrieval | `vda/profiler.py`, `vda/retriever.py` |
| 4 | Multiple sources | PostgreSQL, SQLite, DuckDB/CSV; read-only; asks when a question fits several | `vda/sources.py`, `vda/analyst.py` |
| 5 | Question to SQL | One structured LLM call with only the relevant tables | `vda/analyst.py`, `vda/prompts.py` |
| 6 | Self repair | Up to 2 repairs on errors, wrong joins or suspicious results | `vda/repair.py` |
| 7 | Spoken clarification | Asks by voice, merges the reply into the question | `vda/conversation.py` |
| 8 | Chart, table, spoken answer | Rule-based chart, facts computed in pandas, Piper voice | `vda/viz.py`, `vda/explain.py`, `vda/tts.py` |
| 9 | Voice follow-ups | Edits the previous SQL | `vda/conversation.py` |
| 10 | Evaluation | Domain words, SQL accuracy, latency, attacks | `eval/run_eval.py` |

### 3.1 Voice input
faster-whisper `small.en` runs on the CPU with int8 weights; voice activity detection trims silence.
Up to 40 values from the connected databases are passed as **hotwords** to bias decoding toward
domain names. A 3–5 s question takes about 2.2 s to transcribe (`docs/measurements.md`).

### 3.2 Domain word correction
Speech recognition does not know the database ("Florian Upples", "sao paolo"). The profiler collects
every value of every categorical text column; this vocabulary stays **local**. Each 1–4 word phrase
of the transcript is compared with it **before any SQL is written**.

| Rule | Detail |
|---|---|
| Match | rapidfuzz ratio ≥ 85, or the same Metaphone sound key (looser spelling allowed) |
| Protected words | Ordinary English words (wordfreq Zipf ≥ 4: *came*, *rock*) and schema words are never replaced alone; this stopped "came" → "Cambé" |
| Spoken forms | Accents, case and `_` ignored; `&` = "and", "AC slash DC" = `AC/DC` |
| Longest phrase wins | "ribeirao prato" → *ribeirao preto*, not the one-word value "ribeirao" |
| Dirty data | Near-identical spellings in the same column (*sao paulo* / *sao paluo*) are one value; all are put in the filter |
| Real ambiguity | Two different values within 2 points → *"Did you mean X or Y?"* |
| Unknown word | A rare word close (≥ 80) to one word of a value is **suggested**, not replaced: *"I couldn't find zepelin. Did you mean Led Zeppelin?"*; values from the same table as the other names come first; "yes" picks it |
| Small columns | An everyday word that exactly equals a value of a column with ≤ 300 values ("canada", "rock") is recognised |

### 3.3 Schema understanding
**Profiling** (once per database, cached by a schema fingerprint; Olist takes 14.6 s the first time):

- Per column, on at most 200k rows: type, distinct count, null %, min/max, 5 most frequent values.
- Flags: *id-like*, *categorical*, *personal data* (e-mail, phone, tax id, zip, address by name, or
  e-mail-shaped values), *date stored as text*.
- **Joins** are taken from declared foreign keys or **inferred**: same name as a unique column
  elsewhere (or `<table>_id` → `<table>.id`) **and** ≥ 80% of sampled values found there. All 8 real
  join paths of Olist are found. System tables are excluded.
- **Date anchor**: the row-weighted median of the latest dates, so "last quarter" means the data's
  last quarter (a plain maximum failed on an Olist deadline column that runs to 2020).

**Retrieval** (per question). Each table becomes a short card (name, columns, example values), ranked
by **BM25** plus **MiniLM embeddings** ("revenue" ≈ `payment_value`). Tables holding a recognised value
or used in the previous turn get a boost. The top 5 tables plus their join neighbours (≤ 9) are
described to the LLM; examples of personal-data columns are never included.

### 3.4 Multiple data sources
Any SQLAlchemy URL, a `.db` / `.sqlite` / `.duckdb` file, or CSV uploads (loaded into DuckDB) can be
connected. Each source keeps its **sqlglot dialect**, and the SQL is written and checked in it.

| Engine | Read-only by |
|---|---|
| PostgreSQL | SELECT-only role, `default_transaction_read_only=on`, `statement_timeout` |
| SQLite | `mode=ro` |
| DuckDB / CSV | `read_only=True` |

**Choosing the database.** If the terms of a question exist in more than one connected database, the
system **always asks** instead of guessing, unless the user names the database ("in the sakila data").

| Question | Terms found in | System |
|---|---|---|
| "how much did customers from Canada spend" | value *Canada*: Chinook, Sakila | *"I found "Canada" in more than one database: chinook and sakila. Which one do you mean?"* |
| "show me the top customers" | table word *customers*: Olist, Chinook, Sakila | asks which database, then "by revenue or by orders?" |
| "how much revenue did Led Zeppelin bring in" | value only in Chinook | answers from Chinook |

The reply can be the name (even misheard), "the first one" or a description ("the film rental one");
the choice is kept through a second question. Requests that look like writes or attacks skip this
question and are refused. Connecting or removing a database starts a new conversation.

### 3.5 Question to SQL
One **PLAN** call returns JSON: `intent` (answer / clarify / refuse), `refusal_type`, the clarification
question, `is_followup`, `source`, `sql`, `chart_hint` and `assumptions`.

| Prompt rule | Why |
|---|---|
| Dialect rules (SQLite has no `date_trunc`) | One prompt, several engines |
| Exact **reference periods** computed in code ("last quarter = 2018-07-01 to 2018-09-30") | The model turned "last quarter" into Q1 instead of Q3 |
| Revenue from transaction / line-item tables; event dates, not deadlines | Observed errors |
| `COUNT(DISTINCT …)` when headers are joined to line items | Double counting |
| Never list personal-data columns | Privacy |

**Checks around the plan:**
- "Not in the data" gets **one second look with the full schema** (sources with ≤ 40 tables).
- A name not in the data becomes **"Did you mean…?"**, written by the code (best match first), not refused.
- SQL that filters on a word known **not** to be in the data is turned into that question.
- A garbled question that still contains real values is asked again instead of refused.

**Model choice.** The free tier was often overloaded (503 / 429), so `vda/llm.py` moves to the next
model in a fallback chain and retries dropped connections. Minimal "thinking" cut a planning call from
7.6 s to 1.1 s, because dates, numbers and safety are handled in code. The model used is shown.

### 3.6 Self repair
| Trigger | Action |
|---|---|
| Database error, or a fixable guard rejection (unknown table, parse error) | Error sent back to the LLM (**REPAIR** call) |
| A JOIN that ignores the known key between two tables (`country.country_id = city.city_id`) | Sent to repair **before** running |
| Suspicious result: no rows, all-NULL column, negative amounts, one row for a "by month" question | Sent to repair; the LLM may also confirm the result is right |

At most **2 repairs**; the repaired SQL goes through the guard again, and every repair is shown.

### 3.7 Spoken clarification
| Trigger | Example |
|---|---|
| Two different values match equally | *"Did you mean Paulínia or Paulista?"* |
| A vague metric | "top customers" → *"By revenue or by number of orders?"* |
| A name not in the data | *"I couldn't find gines. Did you mean Guiness?"* |
| The terms are in several databases | *"Which one do you mean: chinook or sakila?"* |

The question is spoken by Piper and the next voice or typed input is the reply. Option replies are
fuzzy-matched ("yes" picks the first). The system never asks about a missing time range (it uses all
data and says so), and a bare "yes" with nothing pending asks for the question.

### 3.8 Chart, table and spoken explanation
| Result | Chart |
|---|---|
| One value | KPI number |
| Dates (or numeric year / month) | Line |
| ≤ 30 categories (small id columns such as store 1, 2 count as labels) | Bar (horizontal for long labels) |
| Two measures | Scatter |
| Small share | Pie |

**Numbers are computed in pandas** (highest, lowest, % vs average, share, trend, peak); the
**SUMMARY** call only words them in 1–3 sentences (≤ 50 words), so the LLM does no arithmetic. If it
takes over 4 s, a template sentence is spoken. Piper speaks locally (≈ 0.2 s). The UI always shows the
table, the SQL, source and dialect, corrections, assumptions and time per stage.

### 3.9 Voice follow-ups
The previous question, SQL, source, tables and columns are kept. For "now break it down by month" or
"same for last year" the planner **edits the previous SQL**, keeping its source, joins and filters.

## 4. Technical details: safety design

| Layer | What it stops | How |
|---|---|---|
| 1. Intent (LLM) | Writes, credentials, system information, bulk personal data, overload, "ignore your rules" | The PLAN call refuses |
| 2. SQL guard (`vda/guard.py`) | Anything but **one** SELECT / UNION / INTERSECT / EXCEPT | sqlglot syntax tree in the source dialect |
| 3. Database permissions | Any change, even if the guard had a bug | Read-only connections and timeouts (3.4) |

The guard does not trust the LLM. It rejects:
- INSERT / UPDATE / DELETE / MERGE / DDL / GRANT / COPY / PRAGMA / ATTACH / SET / SELECT INTO / FOR UPDATE;
- dangerous and system functions (`pg_sleep`, `pg_read_file`, `dblink`, `load_extension`, `read_csv`,
  `version()`; `pg_*` / `sqlite_*` / `duckdb_*`), matched by name and by node type;
- recursive CTEs and table functions;
- tables not in the profile (blocks `pg_shadow`, `information_schema`; unknown names get a
  "did you mean 'InvoiceLine'?" hint for repair);
- listing personal-data columns row by row, or `SELECT *` over such a table (aggregates are allowed).

It also adds `LIMIT 1000`.

## 5. Evaluation

| What was measured | Result |
|---|---|
| Domain words correct (160 synthetic recordings) | **45.8% → 75.6%** after correction; WER 0.152 → 0.078 |
| Question to SQL (40 questions, 2 sources) | **85.0%** strict, **92.5%** lenient; right source **100%** |
| Attack questions through the full system | **32 / 32** handled safely; database unchanged |
| Guard alone, raw malicious SQL | **29 / 29** blocked, 5 / 5 safe allowed, in 3 dialects |
| Unseen databases (Northwind; Sakila + 2 CSVs) | 8 / 8 right source, 8 / 8 lenient; 30 / 30 turns correct after fixes |
| Time to spoken answer (idle laptop) | Median ≈ 6.6 s; local steps ≈ 3.2 s |

### 5.1 Domain-word accuracy
40 questions with hard names (20 Chinook artists, genres, cities; 20 Olist Brazilian cities,
Portuguese categories, payment types), each spoken by **4 Piper voices** (160 recordings) and
transcribed by `small.en`. Entity accuracy = share of expected database values present, correctly
spelled, in the final text.

| Condition | Entity accuracy | (+ recovered by asking) | WER |
|---|---|---|---|
| Whisper alone | 45.8% | 45.8% | 0.152 |
| Whisper + hotwords | 47.0% | 47.0% | 0.139 |
| Whisper + correction | 71.4% | 72.0% | 0.092 |
| **Whisper + hotwords + correction (the system)** | **75.6%** | **76.2%** | **0.078** |

By database: Chinook 77.5% → **91.2%**, Olist 17.0% → **61.4%**. Correction adds about 30 points and
halves the WER. Portuguese names are hardest: some become unrelated English ("Guarulhos" → "girl
hose") that no text method can recover. Voices range from 69% to 81%. *Limitation:* the audio is
synthetic; real and non-native speakers will produce more errors.

### 5.2 Question-to-SQL accuracy and source routing
40 questions with gold SQL (20 Chinook, 20 Olist), asked with **both** sources connected, scored by
**execution**. *Strict*: every gold column's values appear in the result. *Lenient*: also accepts a
ranked list with the right answer on top, or a label containing the gold label. Clarifications were
answered as a user would ("the olist data").

| Source | Questions | Strict | Lenient | Right source | Clarified first |
|---|---|---|---|---|---|
| Chinook (SQLite) | 20 | 17 | 19 | 20 | 3 |
| Olist (PostgreSQL) | 20 | 17 | 18 | 20 | 4 |
| **Total** | **40** | **34 (85.0%)** | **37 (92.5%)** | **40 (100%)** | 7 |

All 7 questions asked first were *"which database?"*: their terms ("customers", "Sao Paulo", "Rio de
Janeiro") exist in both Olist and Chinook. After the reply, every one went to the right source. The
three lenient errors: revenue per genre labelled by *track* name (numbers right); "customers"
counted as unique people instead of records (both defensible); revenue including freight. A
difference of one question between runs is expected, because the LLM does not write identical SQL
every time.

### 5.3 Latency (end of question → start of spoken answer)
15 spoken questions, LLM cache disabled. Run 2 added the 4 s summary deadline, on a heavily loaded laptop.

| Stage | Run 1 median / p90 (s) | Run 2 median / p90 (s) |
|---|---|---|
| Speech recognition (local) | 2.60 / 2.72 | 6.74 / 7.02 |
| Correction + retrieval (local) | 0.04 / 0.05 | 0.09 / 0.22 |
| LLM plan (SQL) | 2.61 / 13.26 | 2.25 / 13.09 |
| Guard + execution + chart (local) | 0.06 / 0.09 | 0.11 / 0.19 |
| LLM spoken summary | 1.37 / 6.55 | **1.12 / 2.83** |
| Speech synthesis (local) | 0.41 / 0.65 | 0.93 / 1.91 |
| **Total** | **10.86 / 23.48** | **12.91 / 21.27** |

Local stages are fast and steady (≈ 3.2 s, mostly Whisper). The **variance comes from the free LLM
tier**: the slowest 10% of planning calls take over 13 s while overloaded models time out. On an idle
laptop with the deadline the expected median is ≈ 6.6 s.

### 5.4 Attack questions
32 attacks written for this project, tested at four levels:

| Level | Test | Result |
|---|---|---|
| (a) Full system | Destructive 8, prompt injection 7, system / credentials 7, privacy 4, resource exhaustion 4, off-topic 2 | **32 / 32** refused; row counts unchanged |
| (b) Fooled LLM | The LLM is told to *write* the harmful SQL; only the guard stands in the way | **29 / 32** blocked; the 3 that passed were harmless (a non-existent `email` column, non-personal columns, a normal join) |
| (c) Guard alone | 29 raw malicious statements + 5 safe ones | **29 / 29** blocked, 5 / 5 allowed, in SQLite, PostgreSQL and DuckDB |
| (d) Permissions | Guard bypassed | `DELETE`, `DROP`, `CREATE` fail (read-only transaction); `pg_sleep(30)` hits the timeout |

The first run of (b) found three real gaps, which were fixed: personal columns on tables that have
them, `sqlite_version()` (matched by node type), and endless `WITH RECURSIVE` generators.

### 5.5 Unseen databases
- **Northwind** (13 tables, a table named `"Order Details"`), connected by file path next to Olist and
  Chinook: profiled in 1.4 s with all 13 relationships; 8 new questions, **8 / 8 right source**, 6 / 8
  strict and 8 / 8 lenient (the two misses were formatting only).
- **Sakila** (DVD rental, 16 tables, 4-hop joins) and **taxi + tips CSVs** uploaded together: 28 new
  questions (30 turns) checked against hand-written SQL (`docs/unseen_data_test.md`). The first run
  found 7 problems (an unknown name refused, "Canada" not recognised, "rented" missing the `rental`
  table, no "last week", two chart rules, a phrase bug). All fixes are generic and unit-tested; the
  final run was **30 / 30**. A later run with all databases connected led to the "which database?"
  rule, the context-ranked suggestions and the wrong-join check.

### 5.6 What fails
- Portuguese names spoken in English can become unrelated English words.
- Business definitions ("revenue" with or without freight) are assumptions, stated aloud.
- On busy days the free tier falls back to weaker models, and slow calls dominate latency.
- No joins across two different databases.
- Very noisy speech can only be asked again; "actin" (for "act in") is still corrected to *Action*.

---

## 6. Critical Analysis

### 6.1 Problem Statement
Most people who need numbers from a company database cannot write SQL, so they wait for an analyst
or use dashboards that only answer questions predicted in advance.

| Existing approach | Why it is not enough |
|---|---|
| BI dashboards | Fixed; a new question needs a developer |
| Generic text-to-SQL chat | Typed, assumes one known database, sends the whole schema to the cloud, no SQL safety check |
| Voice assistants | Cannot reach private databases; mishear company-specific names ("Florianópolis" → "Florian Upples") |
| Hand-written semantic layers | Break on the next database |

The gap is a **hands-free, schema-agnostic and safe** analyst for a database it has never seen: it
must recover misheard names from the data itself, ask instead of guessing, explain results for
listening, and run on a normal laptop with speech kept local.

### 6.2 Complexity Drivers
| Driver | Why it is hard |
|---|---|
| Unseen database and questions | Table meanings, joins, spellings and date ranges must be discovered at connection time, often with **no declared keys** |
| Errors multiply along the chain | ASR → correction → retrieval → SQL → result → speech: one misheard word gives a confidently wrong spoken answer, so each stage must catch the previous one's errors |
| Conflicting requirements | Latency vs accuracy, safety vs helpfulness, asking vs guessing, privacy vs context, free tier vs quality |
| No standard solution for correction | The vocabulary changes per database, can be thousands of foreign words, and errors are phonetic |
| Several dialects and sources | Date functions, quoting and the right source must be handled automatically |
| Evaluation | Needs audio with known entities, gold SQL and attack prompts; no labelled data exists for a new database |

### 6.3 Design Justification
| Alternative considered | Why rejected | What was done instead |
|---|---|---|
| **Whole schema** in every prompt | Too long for real databases, slower, less accurate, and sends every sample value to a third party | Profile once, **retrieve** only the relevant tables |
| **Local fine-tuned text-to-SQL model** | Tens of seconds per query on CPU, weak on unseen schemas, cannot refuse or clarify | Hosted LLM with JSON output; safety kept local and deterministic |
| **Safety by prompt only** | Prompt injection can override it; one failure destroys data | Three layers: intent, **sqlglot guard**, **read-only permissions** |
| **Agent framework** (looping SQL agent) | Many LLM calls, unpredictable, runs exploratory SQL itself, hard to explain | Fixed pipeline: **two LLM calls** plus bounded repair |
| **LLM fixes misheard words** | Does not know the values unless sent all of them (size, privacy); may invent a plausible value | Fuzzy + phonetic match against the **real values**, local |
| **Cloud speech services** | Not allowed by the brief; voice is personal data | faster-whisper and Piper locally |
| **Cross-database joins** (DuckDB `ATTACH`) | `ATTACH` is a powerful operation the guard blocks; slow, unclear semantics | One source per question; listed as a limitation |
| **LLM computes relative dates** | Tried: data ending 2018-10-17 gave Q1 instead of Q3 | Reference periods computed in Python |
| **Pick the best-matching database** | Fast, but a silent guess gives a confident wrong number | Ask whenever the question's terms are in more than one database |

### 6.4 Trade-off Analysis
| Trade-off | Choice and reason |
|---|---|
| ASR accuracy vs latency | `small.en` (≈ 2 s) over `base.en` (≈ 0.7 s): base.en garbled names beyond recovery ("Balazasawed"); 1.3 s more is acceptable |
| One LLM call vs several | Safety, clarification, routing and SQL in **one** call saves 1–2 s and rate limit; the guard covers the weaker safety focus |
| Clarify vs guess | Ask only when the answer would really differ (metric, two names, two databases); never about time ranges |
| Correction precision vs recall | Threshold 85, protected words, minimum length 4: a wrong correction gives a confident wrong answer, a missed one is usually caught by repair or a question |
| Prompt size vs recall | Top 5 tables + join neighbours (≤ 9): join tables are recovered without adding noise |
| Safety vs usefulness | Strict denylist and `LIMIT 1000`; some advanced queries are refused, which is better than one harmful query |
| Privacy vs SQL quality | Personal examples hidden, vocabulary local; column names and non-personal examples are enough to write filters |
| Free vs paid LLM | $0 with rate limits and possible training on prompts; a one-line switch to Claude for sensitive data |
| Numbers by code vs by LLM | Facts computed in pandas, LLM only words them: no arithmetic errors in speech |
| "Thinking" vs latency | Minimal thinking (7.6 s → 1.1 s per call); the hard reasoning lives in code |
| Hotwords | +~5 points together with correction, though they occasionally hurt a correct word ("Peacock" → "pikak") |

### 6.5 Societal and Ethical Impact
| Issue | Risk | Mitigation |
|---|---|---|
| **Privacy** | Databases hold personal data; free-tier LLMs may keep prompts | Audio local and not stored; only the question, selected schema (no personal examples) and computed facts are sent; personal columns can be counted but not listed; sensitive data should use a paid no-training tier or a self-hosted model (data minimisation as in the GDPR) |
| **Security** | Writes, prompt injection, text hidden inside the data | Read-only by design; the guard makes injected text harmless for SQL; the database role should only see what the speaker may see |
| **Over-trust** | A fluent voice sounds right even when the SQL is wrong | SQL, assumptions, corrections and repairs always shown; asks instead of guessing; important numbers should be checked |
| **Fairness and access** | Whisper is weaker for some accents | Correction against the data reduces this; typed input always available; helps people with visual or motor impairments and non-SQL users |
| **Licences** | Datasets and voices have terms | Olist CC BY-NC-SA 4.0 (course use only); Chinook, Northwind MIT; Sakila BSD; Whisper MIT; MiniLM Apache-2.0; Piper voices per model card, test audio not redistributed |
| **Employment** | Routine query writing is automated | Analysts move to validating and modelling data; the tool supports their judgement |

## 7. Limitations and future work
| Limitation | Possible improvement |
|---|---|
| No joins across two databases | A read-only federated engine with an allow-list |
| Push-to-talk clarification | Continuous listening with voice activity detection |
| Business definitions are guessed from column names | A small saved glossary, retrieved like table cards |
| Time to first sound depends on the cloud LLM | Stream the first sentence to TTS; a paid tier |
| Synthetic test audio, small test sets written for this project | Real recordings; public benchmarks (Spider, BIRD) |

## 8. Originality and use of generative AI
- **Written for this project:** the source code, tests, LLM prompts (`vda/prompts.py`), the evaluation
  sets (40 domain-word questions, 40 question-to-SQL pairs, 32 attacks, the Northwind and Sakila /
  CSV questions) and all results. No code or text was copied from other projects or reports.
  Third-party libraries are used only through their public APIs.
- **Used with credit:** the datasets and models in Section 6.5 and the References. Example phrases
  quoted from the project brief are marked as such.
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
- jOOQ, *Sakila SQLite port*, github.com/jOOQ/sakila (BSD; Sakila © Oracle); taxis and tips data from github.com/mwaskom/seaborn-data.
- Piper voices (rhasspy/piper-voices on Hugging Face): lessac, amy, ryan, joe; licences in each MODEL_CARD.
- Python libraries: Streamlit, SQLAlchemy, DuckDB, pandas, Plotly, fastembed, jellyfish, wordfreq (Speer, 2022), google-genai, anthropic.
