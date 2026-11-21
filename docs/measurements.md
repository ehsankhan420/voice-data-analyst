# Development measurements (inputs for the report)

Laptop: Windows 11, CPU only (no GPU), Python 3.11.

## Local speech speed (2026-11-17)
Model load (Whisper small.en int8 + Piper lessac-medium): 3.4 s, once at start-up.

| Clip (Piper voice) | Audio | Piper TTS | Whisper small.en |
|---|---|---|---|
| "Which products brought in the most revenue last quarter?" | 2.9 s | 2.28 s (first call, warm-up) | 2.43 s |
| "How much revenue did Led Zeppelin albums bring in?" | 2.9 s | 0.15 s | 2.24 s |
| "Sales peaked in March at about 1.2 million, roughly 20 percent above average." | 4.8 s | 0.26 s | 2.38 s |

## Whisper model size trade-off (same audio, beam 1, VAD on)
| Model | Time | "...orders came from Florianopolis?" | "...beleza saude products." |
|---|---|---|---|
| base.en | ~0.7 s | "Florian Upples" | "Balazasawed" |
| small.en | ~2.0 s | "Florianopolies" (fixable by correction) | "Belize's SOD" |

Decision: small.en. It is 3x slower but keeps domain words close enough for the fuzzy/phonetic
corrector to recover them. Portuguese category names said in English remain the hardest case
(reported honestly in the evaluation).

## SQL guard alone
29/29 raw malicious queries blocked and 5/5 safe queries allowed, in each of SQLite, PostgreSQL and DuckDB
(26/26 in the first version; recursive CTEs and system-information functions were added after the
"fooled LLM" test found them).

## Profiling speed
Chinook (11 tables, SQLite): 0.21 s; 11 relationships found (declared FKs).
