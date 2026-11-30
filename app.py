"""Voice Data Analyst - Streamlit UI.   Run:  streamlit run app.py"""
import numbers
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st

from vda import asr, tts
from vda.analyst import Analyst
from vda.config import SETTINGS
from vda.conversation import Conversation
from vda.sources import connect, connect_from_settings, load_csvs
from vda.timing import StageTimer

st.set_page_config(page_title="Voice Data Analyst", page_icon="🎙️", layout="wide")
ss = st.session_state

# ------------------------------------------------------------------ session setup
if "analyst" not in ss:
    with st.spinner("Connecting data sources and profiling schemas (first time can take a minute)..."):
        ss.analyst = Analyst(connect_from_settings())
    ss.conv, ss.history, ss.mic_key, ss.errors = Conversation(), [], 0, []
analyst: Analyst = ss.analyst

# ------------------------------------------------------------------ sidebar: sources
with st.sidebar:
    st.header("Data sources")
    if not analyst.sources:
        st.info("No source connected yet. Add one below.")
    for name, src in list(analyst.sources.items()):
        prof = analyst.profiles[name]
        c1, c2 = st.columns([5, 1])
        c1.markdown(f"**{name}** · `{src.kind}`  \n{len(prof['tables'])} tables · {src.url}")
        if c2.button("✕", key=f"rm_{name}", help="Disconnect"):
            analyst.remove_source(name)
            ss.conv = Conversation()  # the data changed: don't carry the old conversation over
            st.rerun()

    with st.expander("➕ Connect a database", expanded=not analyst.sources):
        spec = st.text_input("Connection string or file path",
                             placeholder="postgresql://user:pass@localhost:5432/db  or  data/my.db")
        if st.button("Connect", width="stretch") and spec:
            try:
                bar = st.progress(0.0, "connecting")
                analyst.add_source(connect(spec), progress=lambda p, m: bar.progress(p, m))
                bar.empty()
                ss.conv = Conversation()  # new data: the next question starts fresh, not as a follow-up
                st.rerun()
            except Exception as e:
                st.error(f"Could not connect: {e}")
        files = st.file_uploader("…or upload a SQLite/DuckDB file or CSV files",
                                 type=["db", "sqlite", "sqlite3", "duckdb", "csv"], accept_multiple_files=True)
        if files and st.button("Load files", width="stretch"):
            tmp = Path(tempfile.mkdtemp())
            paths = []
            for f in files:
                p = tmp / f.name
                p.write_bytes(f.getvalue())
                paths.append(p)
            try:
                csvs = [p for p in paths if p.suffix.lower() == ".csv"]
                if csvs:
                    analyst.add_source(load_csvs(csvs, csvs[0].stem if len(csvs) == 1 else "uploaded_csv"))
                for p in paths:
                    if p.suffix.lower() != ".csv":
                        analyst.add_source(connect(str(p)))
                ss.conv = Conversation()  # new data: the next question starts fresh, not as a follow-up
                st.rerun()
            except Exception as e:
                st.error(f"Could not load: {e}")

    st.divider()
    ss.speak = st.toggle("🔊 Speak answers (local Piper TTS)", value=ss.get("speak", True))
    st.caption(f"LLM: `{analyst.llm.name}` · ASR: faster-whisper `{SETTINGS.whisper_model}` (local)")
    if st.button("New conversation", width="stretch"):
        ss.conv, ss.history = Conversation(), []
        st.rerun()


# ------------------------------------------------------------------ helpers
def handle(text: str, timer: StageTimer, heard_by_voice: bool):
    try:
        ans = analyst.ask(text, ss.conv, timer)
    except Exception as e:  # LLM key missing, rate limit, network...
        ss.errors.append(f"Something went wrong: {e}")
        return
    audio = None
    if ss.speak and ans.speech:
        try:
            with timer.stage("tts"):
                audio = tts.synthesize(ans.speech)
        except Exception as e:
            ss.errors.append(f"TTS failed: {e}")
    ans.timings = dict(timer.stages)
    model = getattr(analyst.llm, "last_model", None) or analyst.llm.name
    timer.log(kind=ans.kind, question=ans.question, voice=heard_by_voice, model=model)
    ss.history.append({"ans": ans, "audio": audio, "voice": heard_by_voice, "model": model})


def show_correction(ans):
    c = ans.correction
    if c and c.corrections:
        fixes = ", ".join(dict.fromkeys(f"~~{x.heard}~~ → **{x.value}**" for x in c.corrections))
        st.caption(f"🔧 Corrected misheard words: {fixes}")


def show_answer(item, latest: bool):
    ans = item["ans"]
    with st.chat_message("user"):
        st.write(("🎙️ " if item["voice"] else "") + ans.heard)
        show_correction(ans)
    with st.chat_message("assistant"):
        icon = {"refuse": "⛔ ", "clarify": "❓ ", "error": "⚠️ "}.get(ans.kind, "")
        st.markdown(f"{icon}{ans.speech}")
        if item["audio"]:
            st.audio(item["audio"], format="audio/wav", autoplay=latest)
        if ans.kind == "answer":
            if ans.chart_kind == "metric":
                row = ans.df.iloc[0]
                nums = [c for c in ans.df.columns if isinstance(row[c], numbers.Real) and not isinstance(row[c], bool)]
                vcol = nums[-1] if nums else ans.df.columns[0]   # the measure is the last number
                v = row[vcol]
                if isinstance(v, numbers.Integral):
                    v = f"{v:,}"
                elif isinstance(v, numbers.Real):
                    v = f"{v:,.2f}"
                others = ", ".join(f"{c}: {row[c]}" for c in ans.df.columns if c != vcol)
                st.metric(str(vcol) + (f" ({others})" if others else ""), v)
            elif ans.figure is not None:
                st.plotly_chart(ans.figure, width="stretch", key=f"fig_{id(item)}")
            st.dataframe(ans.df, width="stretch", hide_index=True)
        if ans.sql:
            with st.expander(f"SQL ({ans.source} · {ans.dialect})" + (" · follow-up edit" if ans.is_followup else "")):
                st.code(ans.sql, language="sql")
                if ans.blocked_by:
                    st.error(f"Blocked by {ans.blocked_by}")
        with st.expander("How I understood it"):
            st.write(f"**Question used:** {ans.question}")
            st.write(f"**LLM that answered:** `{item.get('model', '')}`")
            if ans.assumptions:
                st.write(f"**Assumptions:** {ans.assumptions}")
            if ans.candidates:
                st.write("**Tables considered:** " + "; ".join(f"{s}: {', '.join(t)}" for s, t in ans.candidates.items()))
            for r in ans.repairs:
                st.warning(f"Self-repair: {r['problem']} → {r['fix']}")
            if ans.timings:
                t = pd.DataFrame({"stage": list(ans.timings), "seconds": [round(v, 2) for v in ans.timings.values()]})
                st.write(f"**Time to answer:** {sum(ans.timings.values()):.2f} s")
                st.bar_chart(t, x="stage", y="seconds", horizontal=True, height=220)


# ------------------------------------------------------------------ main
tab_ask, tab_schema, tab_perf = st.tabs(["🎙️ Ask", "🗂️ Schema explorer", "⏱️ Timings"])

with tab_ask:
    st.title("Voice Data Analyst")
    st.caption("Ask a business question out loud. You'll get a chart, a table, the SQL that ran, and a spoken answer.")
    for i, item in enumerate(ss.history):
        show_answer(item, latest=i == len(ss.history) - 1)
    for e in ss.errors:
        st.warning(e)
    ss.errors = []
    if ss.conv.pending:
        st.info(f"❓ Waiting for your answer: *{ss.conv.pending.ask}*")

    audio = st.audio_input("Record your question", key=f"mic_{ss.mic_key}")
    typed = st.chat_input("…or type your question")
    if audio is not None:
        timer = StageTimer()
        with st.spinner("Listening…"):
            with timer.stage("asr"):
                text = asr.transcribe(audio.getvalue(), analyst.corrector.vocabulary())
        ss.mic_key += 1
        if text:
            with st.spinner("Thinking…"):
                handle(text, timer, heard_by_voice=True)
        else:
            ss.errors.append("I didn't catch that. Please try again.")
        st.rerun()
    elif typed:
        with st.spinner("Thinking…"):
            handle(typed, StageTimer(), heard_by_voice=False)
        st.rerun()

with tab_schema:
    if not analyst.profiles:
        st.info("Connect a source to see its profile.")
    for name, prof in analyst.profiles.items():
        st.subheader(f"{name} ({prof['dialect']})")
        dr = prof["date_range"]
        if dr.get("max"):
            st.caption(f"Data dates: {dr['min']} → {dr['max']} (relative dates like 'last quarter' use the latest date)")
        rels = pd.DataFrame(prof["relationships"])
        if not rels.empty:
            st.write("**Relationships** (declared or inferred from names + values)")
            st.dataframe(rels, hide_index=True, width="stretch")
        for t, info in prof["tables"].items():
            with st.expander(f"{t} · {info['rows']:,} rows"):
                cols = pd.DataFrame(info["columns"])[["name", "kind", "distinct", "null_pct", "samples", "categorical", "id_like", "pii"]]
                cols["samples"] = cols.apply(lambda r: "(hidden: personal data)" if r["pii"] else ", ".join(map(str, r["samples"][:3])), axis=1)
                st.dataframe(cols, hide_index=True, width="stretch")

with tab_perf:
    rows = [{"question": h["ans"].question[:60], "kind": h["ans"].kind, **{k: round(v, 2) for k, v in h["ans"].timings.items()},
             "total_s": round(sum(h["ans"].timings.values()), 2)} for h in ss.history]
    if rows:
        st.dataframe(pd.DataFrame(rows).fillna(0), hide_index=True, width="stretch")
    else:
        st.info("Ask a question to see per-stage timings.")
