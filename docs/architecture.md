# System architecture

![Architecture](architecture.png)

_Source: `architecture.mmd` (Mermaid). The same diagram is rendered live below on GitHub._

```mermaid
flowchart LR
    subgraph IN["Streamlit UI · input"]
        direction TB
        MIC["🎙️ Microphone"]
        TXT["⌨️ Typed question<br/>(fallback)"]
        SRC["Connect a source:<br/>URL · .db/.duckdb file · CSV"]
    end

    subgraph DB["4 · Data sources (read-only)"]
        direction TB
        PG[("PostgreSQL<br/>Olist · analyst_ro")]
        SL[("SQLite<br/>Chinook · Northwind")]
        DK[("DuckDB<br/>uploaded CSVs")]
    end

    PROF["3 · Profiler<br/>types · samples · PII flags<br/>declared + inferred joins<br/>date anchor (cached)"]

    subgraph UND["Runs locally · understanding"]
        direction TB
        ASR["1 · Speech recognition<br/>faster-whisper small.en<br/>+ DB values as hotwords"]
        CONV["7 · 9 · Conversation state<br/>pending clarification<br/>previous SQL"]
        COR["2 · Domain word correction<br/>fuzzy + phonetic vs real values<br/>spelling variants · 'Did you mean?'"]
        RET["3 · Schema retrieval<br/>BM25 + MiniLM + value hits<br/>+ join neighbours"]
    end

    subgraph LLM["LLM API · Gemini (fallback chain) or Claude"]
        direction TB
        PLAN["PLAN<br/>answer / clarify / refuse<br/>source + SQL in its dialect"]
        REP["REPAIR<br/>(at most 2)"]
        SUM["SUMMARY<br/>1-3 spoken sentences<br/>(4 s deadline → template)"]
    end

    subgraph ANS["Runs locally · safety and answer"]
        direction TB
        GUARD["SQL guard (sqlglot)<br/>one SELECT · no DML/DDL<br/>no system functions · known tables<br/>no personal-data listing · LIMIT"]
        EXEC["5 · Execute<br/>read-only + timeout"]
        CHK{"6 · Error or<br/>suspicious?"}
        FACTS["8 · Facts in pandas<br/>peak · % vs average · trend"]
        VIZ["8 · Chart chooser"]
        TTS["8 · Piper TTS"]
    end

    OUT["Streamlit UI · output<br/>chart · table · SQL ran<br/>timings · 🔊 spoken answer"]

    SRC --> DB --> PROF
    PROF --> COR
    PROF --> RET
    MIC --> ASR --> CONV
    TXT --> CONV
    CONV --> COR --> RET --> PLAN
    PLAN -- SQL --> GUARD --> EXEC --> CHK
    EXEC -.-> DB
    CHK -- yes --> REP --> GUARD
    CHK -- no --> FACTS --> SUM --> TTS
    CHK -- no --> VIZ --> OUT
    PLAN -- "clarify / refuse" --> TTS
    GUARD -- "unsafe → refuse" --> TTS
    TTS --> OUT
```

**Numbers = the project's core modules** (1 voice input, 2 domain word correction, 3 schema
understanding, 4 multiple sources, 5 question to SQL, 6 self repair, 7 spoken clarification,
8 chart/table/spoken explanation, 9 voice follow-ups; 10 evaluation is `eval/run_eval.py`).

## Request flow (one spoken question)
1. The browser records audio; **faster-whisper** transcribes it locally. Values from the connected
   databases are passed as *hotwords* to bias recognition.
2. The **corrector** compares word n-grams with every categorical value in the databases and
   replaces misheard ones ("sao paolo" → "São Paulo"). Two near-equal candidates → it asks
   "Did you mean X or Y?".
3. The **retriever** ranks table "cards" from *all* sources and keeps the top tables plus their join
   neighbours. Only this subset (with column types, ranges, example values) goes into the prompt.
4. One **PLAN** LLM call returns JSON: `intent` (answer / clarify / refuse), the chosen `source`,
   the `sql` in that source's dialect, a chart hint and assumptions. Follow-ups receive the previous
   SQL and edit it.
5. The **guard** parses the SQL with sqlglot and allows only a single read query over known tables.
   The connection itself is read-only (PostgreSQL role + read-only transaction, SQLite `mode=ro`,
   DuckDB `read_only`).
6. Errors or suspicious results (empty, all-NULL, negative amounts, one row for a breakdown) go to
   the **REPAIR** call, at most twice.
7. **pandas** computes the facts (max, min, share, % vs average, trend); the **SUMMARY** call turns
   only those facts into 1-3 spoken sentences; **Piper** speaks them locally.
8. The UI shows the chart, the table, the SQL, the correction, any repairs, and the time per stage.

## Why two LLM calls, not five
Combining safety, clarification, source choice and SQL in one call cuts latency (each call is
~1-2 s) and stays inside free-tier rate limits. The SQL guard does not rely on the LLM's judgement,
so merging the "is this dangerous?" decision into the planning call costs no safety.
