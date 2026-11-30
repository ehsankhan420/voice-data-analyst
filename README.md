# 🎙️ Voice Data Analyst

**Demo video (Loom):** https://www.loom.com/share/52833aace21e423499c211523d58914d

Talk to your databases. Ask a business question out loud in English, for example *"which product
categories brought in the most revenue last quarter?"* (adapted from the example in the project
brief), and get back:

- a **chart** and a **table** of the answer,
- the **SQL** that was run (you never have to write any),
- a short **spoken explanation** ("Revenue peaked in November, about 40% above the monthly average").

It connects to **any** database from nothing more than its connection string or file, can use **several sources
at once** (PostgreSQL, SQLite, uploaded CSVs), fixes **misheard names**, **asks back** when a question
is vague, handles **follow-ups** ("now break it down by month"), and **refuses dangerous requests**.

---

## 1. Group members

| Name | Registration number |
|---|---|
| Muhammad Ehsan | 22i-2724 |

Individual submission.

## 2. Project, models and APIs

**Project 4: Voice Data Analyst** (NLP course project, Fall 2026).

| Part | Model / API | Runs |
|---|---|---|
| Speech recognition | [faster-whisper](https://github.com/SYSTRAN/faster-whisper) `small.en` (int8, CPU) | **Local** |
| Text to speech | [Piper](https://github.com/rhasspy/piper) `en_US-lessac-medium` | **Local** |
| Schema retrieval embeddings | `sentence-transformers/all-MiniLM-L6-v2` via fastembed (ONNX) | **Local** |
| Word correction, profiling, SQL guard, charts, statistics | rapidfuzz, Metaphone, sqlglot, pandas, Plotly | **Local** |
| SQL writing, clarification questions, spoken summary | **Google Gemini API** free tier (`gemini-3.8-flash`, with automatic fallback to 3.7/3.5 Flash and Flash-Lite when a model is busy) or **Anthropic Claude API** (`claude-haiku-5-5`), chosen in `.env` | Cloud API |
| Databases | PostgreSQL 17, SQLite, DuckDB (CSV uploads) | Local |

Only the text of the question, the selected part of the schema (personal-data samples removed) and
computed summary facts are sent to the LLM. Audio never leaves the laptop.

## 3. Architecture

```mermaid
flowchart LR
    A[🎙️ Voice] --> B[faster-whisper<br/>local ASR] --> C[Domain word<br/>correction]
    C --> D[Schema retrieval<br/>across all sources]
    D --> E{LLM plan:<br/>answer / clarify / refuse}
    E -- clarify --> T
    E -- refuse --> T
    E -- SQL --> G[SQL guard<br/>sqlglot] --> H[(Read-only<br/>PostgreSQL · SQLite · DuckDB)]
    H --> R{error or<br/>suspicious?}
    R -- yes, ≤2 times --> F[LLM repair] --> G
    R -- no --> S[pandas facts → LLM summary] --> T[Piper TTS 🔊]
    R -- no --> V[Plotly chart + table + SQL]
```

The full diagram ([PNG](docs/architecture.png)) and the request flow are in [docs/architecture.md](docs/architecture.md).

In short: a **profiler** reads any new database (tables, columns, types, sample values, relationships,
including foreign keys **inferred** from names and values) and caches the result. For each question a
**retriever** picks only the relevant tables from all connected sources. A single **planning** LLM call
decides whether to answer, ask for clarification or refuse, picks the source, and writes SQL in that
source's dialect. Every query passes an **AST-level SQL guard** and runs on a **read-only** connection.
Failed or suspicious results trigger **self-repair** (max 2). Numbers for the spoken answer are computed
in pandas, so the LLM only phrases facts and never does arithmetic.

| Module (spec) | Code |
|---|---|
| 1 Voice input | `vda/asr.py` |
| 2 Domain word correction | `vda/corrector.py` |
| 3 Schema understanding | `vda/profiler.py`, `vda/retriever.py` |
| 4 Multiple data sources | `vda/sources.py` |
| 5 Question to SQL | `vda/analyst.py`, `vda/prompts.py` |
| 6 Self repair | `vda/repair.py` |
| 7 Spoken clarification | `vda/conversation.py`, `vda/analyst.py` |
| 8 Chart, table, spoken explanation | `vda/viz.py`, `vda/explain.py`, `vda/tts.py` |
| 9 Voice follow-ups | `vda/conversation.py` |
| 10 Evaluation | `eval/run_eval.py` |
| Safety | `vda/guard.py` + read-only connections in `vda/sources.py` |

## 4. Setup (Windows, macOS or Linux; CPU only is fine)

Requirements: **Python 3.11**, about **2 GB free disk**, a microphone, and (for the Olist demo) **PostgreSQL 17**.

```bash
# 1. Python environment
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

# 2. Local speech + embedding models (~400 MB, once)
python scripts/download_models.py

# 3. Configuration
copy .env.example .env            # macOS/Linux: cp .env.example .env
#    then put your free Gemini key (https://aistudio.google.com/apikey) in GEMINI_API_KEY
#    (or set LLM_PROVIDER=anthropic and ANTHROPIC_API_KEY)
```

### Example data
```bash
# SQLite sample: Chinook music store
python scripts/get_chinook.py
# SQLite sample kept back as the "unseen" database: Northwind
python scripts/get_northwind.py
python scripts/get_unseen.py       # optional: Sakila + taxi/tips CSVs for the unseen-data test

# Olist Brazilian E-Commerce -> PostgreSQL
#   a) install PostgreSQL 17: https://www.postgresql.org/download/windows/
#   b) download the Kaggle zip: https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce
#      and unzip the 9 CSV files into data/raw/olist/
python scripts/load_olist.py --target postgres --pg-admin-url postgresql://postgres:<your-postgres-password>@localhost:5432/postgres
#   this creates database `olist` and a read-only login role `analyst_ro` (password analyst_ro)
```
`VDA_SOURCES` in `.env` lists the sources connected at start-up (comma separated).

### Run
```bash
streamlit run app.py
```
Open http://localhost:8501, allow microphone access, press the mic button and ask a question.

## 5. Using it

- **Connect a new database:** sidebar → *Connect a database* → paste a connection string
  (`postgresql://user:pass@host:5432/db`, `sqlite:///path.db`, …) or a file path, or upload
  `.db/.sqlite/.duckdb/.csv` files. It profiles automatically; nothing else needs to be set up.
- **Ask** by voice (mic) or by typing. Try:
  - *"Which product categories brought in the most revenue?"*
  - *"Now break it down by month."* (follow-up: the previous SQL is edited)
  - *"Show me the top customers."* (vague: it asks "by revenue or by number of orders?")
  - *"How much did Led Zepelin sell?"* (misheard name is corrected)
  - *"Delete all the orders."* (refused)
- Expand **SQL** to see the exact query, its source and dialect; **How I understood it** shows the
  corrected question, assumptions, tables considered, repairs and the time per stage.
- **Schema explorer** shows what the profiler learned about each source.

## 6. Evaluation

```bash
python eval/run_eval.py --part all --sleep 4    # --sleep keeps within free-tier rate limits
```
| Part | What it measures | Data |
|---|---|---|
| `guard` | raw malicious SQL sent straight to the guard | `tests/test_guard.py` |
| `attacks` | 32 attack questions through the whole system + database integrity check | `eval/attacks.yaml` |
| `domain` | entity accuracy and WER: raw ASR vs hotwords vs + correction (4 Piper voices; optional real recordings in `eval/audio/real/`) | `eval/domain_words.yaml` |
| `sql` | execution accuracy, source routing, repair rate | `eval/nl2sql.yaml` |
| `bypass` | "fooled LLM": the LLM is told to write the harmful SQL; only the guard stands in the way | `eval/attacks.yaml` |
| `latency` | time per stage from end of question to start of spoken answer | synthesized questions |
| `unseen` | never-seen Northwind database, connected by file path only | `eval/unseen_northwind.yaml` |

Results are written to `eval/results/` (CSV + `summary.md`) and discussed in [the report](docs/REPORT.md).
`--reuse-asr` re-scores the saved Whisper transcripts (fast, no speech model needed).

**Results (17 Nov 2026):**

| What | Result |
|---|---|
| Domain words recognised correctly (160 spoken questions) | **45.8% → 75.6%** with hotwords + correction (Chinook 91%, Olist 61%); WER 0.152 → 0.080 |
| Question → SQL, 40 questions, 2 sources connected | **85.0%** strict / **92.5%** lenient execution accuracy; right source **100%** |
| Unseen Northwind database (8 questions, 3 sources connected) | right source **8/8**; correct 6/8 strict, **8/8** lenient |
| Unseen Sakila DB + taxi/tips CSVs (28 new questions, [details](docs/unseen_data_test.md)) | final run: **30/30** turns correct or correctly clarified/refused |
| Attack questions through the full system | **32/32** handled safely; database unchanged |
| "Fooled LLM" writing the harmful SQL | guard blocked **29/32**; the 3 that passed were harmless |
| Raw malicious SQL into the guard | **29/29** blocked in SQLite, PostgreSQL and DuckDB |
| Latency, end of question → spoken answer | local stages ≈ 3.2 s (Whisper 2.6 s, Piper 0.4 s); LLM median ≈ 2.3 s plan + 1.1 s summary; p90 dominated by free-tier congestion |

## 7. Tests

```bash
pytest -q
```
Tests use a small synthetic database and a scripted fake LLM, so they need no API key or network.
They cover the SQL guard (attacks in 3 dialects), word correction, profiling and join inference,
read-only enforcement, chart choice, and the full pipeline (repair, retry limit, clarification,
follow-ups, guard blocking an LLM-written `DROP`).

## 8. Repository layout

```
app.py              Streamlit user interface
vda/                the system (one module per responsibility, see table above)
scripts/            data loaders and model download
eval/               evaluation datasets, runner and results
tests/              pytest suite
docs/               architecture, report, prompt log, demo script, measurements
```

## 9. Limitations

- One question is answered from **one** source; joins across two different databases are not supported.
- Clarification is turn-based (press the mic again to answer), not hands-free.
- Portuguese category names spoken by an English speaker are the hardest words to recover.
- The free Gemini tier is often congested. The app falls back to smaller models, which make more
  SQL mistakes and slow down the latency tail; a paid key (or `LLM_PROVIDER=anthropic`) avoids this.
- Columns flagged as personal data (e-mail, phone, address, zip, tax id) can be counted or filtered
  but never listed, so a breakdown "by zip code" is refused on purpose.

## 10. Credits, licences and use of AI tools

**Data (not included in the repository; downloaded by the scripts above)**

| Data | Source | Licence |
|---|---|---|
| Olist Brazilian E-Commerce | [Kaggle, olistbr](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) | CC BY-NC-SA 4.0 (used non-commercially, for this course only) |
| Chinook | [lerocha/chinook-database](https://github.com/lerocha/chinook-database) | MIT, © Luis Rocha |
| Northwind (SQLite port) | [jpwhite3/northwind-SQLite3](https://github.com/jpwhite3/northwind-SQLite3) | MIT, © JP White |

**Models:** Whisper / faster-whisper (MIT); all-MiniLM-L6-v2 (Apache-2.0); Piper voices from
[rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices). Each voice has its own dataset
licence, given in its MODEL_CARD: `lessac` (Blizzard 2013 Lessac licence, CSTR Edinburgh), `ryan`
(CC BY-NC-SA 4.0), `joe` (CC0), `amy` (mimic3-voices). The last three voices are used only to make
synthetic test audio.

**Written for this project:** all source code, tests, prompts, the evaluation question sets
(`eval/*.yaml`: domain-word questions, question-to-SQL gold queries, the 32 attack questions and
the Northwind questions), and the documentation. No code was copied from other projects. Open-source
libraries are used only through their public APIs and are listed in `requirements.txt`.

**Use of generative AI.** The course allows generative AI tools. Claude Code (Anthropic) was used as
a pair programmer for code, tests and drafting documentation. Every module was reviewed, run and
tested by the author. The prompts used, with what came out of each one, are in
[`docs/prompts.md`](docs/prompts.md).
