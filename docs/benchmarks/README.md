# Agent benchmarks: our numbers vs the industry

Every number below comes from **gpt-oss-120b on Groq's free tier, with no fallback model**. Requests were spaced to stay under the free tier's limit of 8,000 tokens a minute. Each agent was run through its own code on a fixed test set, and each result has a 95% confidence interval. The industry figures and their sources are listed in [sources.md](sources.md), and the per-agent reports explain the misses.

## Results so far
| Agent | Test set (n) | **Our accuracy** | 95% CI | Industry reference | Typical response (p50 / p95) | Tokens per request |
|---|---|---|---|---|---|---|
| [Router](router.md) | 100 hand-labelled messages | **100%** | 96–100% | ~89%, zero-shot LLM intent routing (CLINC150, 150 intents vs our 5) | 0.61 s / 1.28 s | 613 |
| [Data](data.md) | 40 table questions (30 answerable, 10 to decline) | **95%** (answerable: 100%) | 84–99% | BIRD text-to-SQL: best system 81.7%, humans 93.0% | 0.95 s / 1.40 s | 803 |
| [Docs](docs.md) | 40 questions over 3 real PDFs (82 pages) | **85%** | 71–93% | CRAG: straightforward RAG 44%, best industry RAG 63% | 1.27 s / 5.02 s (first word 1.08 s) | 2,180 |
| [Chat](chat.md) | 60 MMLU-Pro questions | **71.7%** | 59–82% | gpt-oss-120b self-reported 90%; frontier 91–92% | 1.74 s / 4.96 s (first word 1.41 s) | 1,105 |
| Search | 60 SimpleQA questions | **63.3%** | 51–74% | GPT-4o search 90%, Perplexity Sonar Pro ~86%, gpt-oss-120b with no web 16.8% | 3.62 s / 5.41 s | 1,515 |
| Code | 30 HumanEval+ problems | **90%** | 74–97% | HumanEval+ leaders ~87–93% | 4.94 s / 39.8 s | 7,319 |
| Deep | 15 FRAMES questions | *running* | | Gemini-1.5-Pro with multi-step retrieval 66% | | |
| Shopping | 7 of 18 shopping goals | *running* | | no public equivalent | | |

## Supporting metrics
| Agent | Metric | Result |
|---|---|---|
| Router | Silent fallback to Chat when no model can answer | 0 / 100 when paced; **3 of 6** when unpaced (25 Nov end-to-end test) |
| Data | Wrong numbers given | **0 / 40**; Python does all the arithmetic |
| Data | Values displayed rounded to 6 digits | 8 / 30 |
| Docs | Retrieval found the right page (recall@6) | 92.5% |
| Docs | Answer cited the right page | 82.5% |
| Chat | 120b only vs mixed with the backup gpt-oss-20b | **71.7% vs 65.0%**; the mixed run also had 3 empty replies |
| Search | Declined because its sources lacked the fact (graded "not attempted") | 7 / 60; 2 of these were graded again after the grading call failed (12 Dec run) |
| Code | Model returned malformed tool-call JSON | 2 / 30; one had already written a passing solution (12 Dec run) |

## Why we're below the industry figures
1. **Free-tier limits shape the design.** At 8,000 tokens a minute and 200,000 a day, we keep contexts small: 6 document passages, 3 web pages of 1,500 characters each, and short reasoning. Industry systems use 10–50× more context per answer.
2. **Default reasoning effort.** Chat answers used about 379 hidden reasoning tokens. Published gpt-oss scores use "high" reasoning, which spends thousands.
3. **Accuracy drops under rate limits, not from bad answers.** When the model is throttled, the router quietly falls back to Chat and some agents return empty replies. Those are failures of how the system handles limits; the model's answers were fine.
4. **Small samples.** 40–100 items per agent give error bars of ±4 to ±12 points. The confidence intervals are shown so the numbers aren't over-read.

## Where to find things
- Per-agent reports: [router](router.md), [data](data.md), [docs](docs.md), [chat](chat.md).
- Raw per-item results: [results/](results/).
- Test sets: [backend/evals/agents/](../../backend/evals/agents/).
- Runner: [backend/app/bench.py](../../backend/app/bench.py).
- Re-generate every number: `python -m app.bench --report` (no model calls).
