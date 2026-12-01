# Industry figures and where they come from

Every comparison number in these reports is listed here with its source and the conditions it was measured under. These figures come from other teams' setups: different graders, prompts and dates. Read them as reference points, not as like-for-like comparisons with our subset runs. The source was checked on 26 November 2026.

## The model we run
| Figure | Value | Conditions | Source |
|---|---|---|---|
| gpt-oss-120b, MMLU | 85.9 / 88.0 / 90.0 % | low / medium / high reasoning effort; we run Groq's default, which is medium | [Model card, arXiv 2508.10925](https://arxiv.org/pdf/2508.10925) |
| gpt-oss-120b, SWE-bench Verified | 47.9 / 52.6 / 62.4 % | low / medium / high | [Model card](https://arxiv.org/pdf/2508.10925) |
| gpt-oss-120b, SimpleQA with no browsing | 16.8 % correct, 78.2 % hallucination rate | the model alone, no web access | [Model card](https://arxiv.org/pdf/2508.10925) |
| gpt-oss-20b, SimpleQA with no browsing | 6.7 % correct, 91.4 % hallucination rate | the model alone | [Model card](https://arxiv.org/pdf/2508.10925) |
| gpt-oss-120b, MMLU-Pro | 90.0 % | self-reported, chain of thought; not independently verified | [Clarifai summary](https://www.clarifai.com/blog/openai-gpt-oss-benchmarks-how-it-compares-to-glm-4.5-qwen3-deepseek-and-kimi-k2), [aggregator](https://theresanaiforthat.com/benchmark/mmlu-pro/all/) |
| Groq free tier, per model | 30 requests/min, 1,000 requests/day, 8,000 tokens/min, 200,000 tokens/day | counted per organisation | [Groq rate limits](https://console.groq.com/docs/rate-limits) |
| gpt-oss-120b on Groq, output speed | about 473–474 tokens/s | Artificial Analysis, median over 72 h, 10k-token input | [Artificial Analysis: providers](https://artificialanalysis.ai/models/gpt-oss-120b/providers) |
| gpt-oss-120b on Groq, time to first answer token | 1.24 s to about 4.9 s depending on the snapshot and workload | as above | [Artificial Analysis: Groq](https://artificialanalysis.ai/providers/groq) |

## Benchmarks per agent
| Agent | Benchmark | Industry figure | Conditions | Source |
|---|---|---|---|---|
| Search | SimpleQA | GPT-4o search 90 %, GPT-4o-mini search 88 % | OpenAI, March 2025, Responses API web search | [OpenAI: new tools for building agents](https://openai.com/index/new-tools-for-building-agents/) |
| Search | SimpleQA | Perplexity Sonar Pro about 86 % | Linkup's report of Perplexity's published figure (secondary source) | [Linkup, Feb 2025](https://www.linkup.so/blog/linkup-establishes-sota-performance-on-simpleqa) |
| Search | SimpleQA | GPT-4o with no search 38.2 % | OpenAI's SimpleQA release | [OpenAI: introducing SimpleQA](https://openai.com/index/introducing-simpleqa/) |
| Search, Docs | CRAG | the best LLMs alone ≤ 34 %; straightforward RAG 44 %; best industry RAG answers 63 % of questions with no hallucination | Meta, NeurIPS 2024 | [CRAG, arXiv 2406.04744](https://arxiv.org/abs/2406.04744) |
| Chat | MMLU-Pro | top models 91–92 % (Claude Fable 5.1 92.4 %, GPT-5.6 Sol 89.1 %); Vals notes the benchmark is saturated | Vals AI, updated 1 Sep 2026 | [Vals AI: MMLU-Pro](https://www.vals.ai/benchmarks/mmlu_pro) |
| Code | HumanEval+ | about 87 % for Qwen2.5-Coder-32B; aggregators list leaders at about 93 % | EvalPlus v0.1.10, pass@1, greedy decoding; current leaders aren't consistent across aggregators | [EvalPlus leaderboard](https://evalplus.github.io/leaderboard.html), [llm-stats](https://llm-stats.com/benchmarks/humaneval-plus) |
| Deep | FRAMES | Gemini-Pro-1.5: 40.8 % with no retrieval, 47.4 % with BM25 (4 docs), **66 %** with multi-step retrieval, 72.9 % with oracle documents; newer self-reported leaders about 87 % | Google, NAACL 2025; graded by an LLM autorater that agrees 96 % with humans | [FRAMES, arXiv 2409.12941](https://arxiv.org/abs/2409.12941), [llm-stats](https://llm-stats.com/benchmarks/frames) |
| Data | BIRD text-to-SQL | humans 92.96 % execution accuracy; best system 81.67 % (Sept 2025); best single open model 71.83 % | most top entries use oracle hints | [Agentar-Scale-SQL, arXiv 2509.24403](https://arxiv.org/pdf/2509.24403), [Snowflake Arctic-Text2SQL-R1](https://www.snowflake.com/en/blog/engineering/arctic-text2sql-r1-sql-generation-benchmark/) |
| Router | Intent classification, CLINC150 (150 intents) | zero-shot LLM about 89 %, tied with a fully supervised classifier (88.5 %); schema-prompted LLM about 94 % across apps | preprint, Claude Haiku | [arXiv 2608.20371](https://arxiv.org/pdf/2608.20371) |
| Docs (retrieval) | BEIR, nDCG@10 | bge-small-en-v1.5 (our embedding model) about 0.517 on average | table in a third-party tech report; not confirmed on the official MTEB board | [mxbai-edge-colbert report, arXiv 2510.14880](https://arxiv.org/pdf/2510.14880) |

**Shopping:** no public benchmark matches recommendation across Indian retail stores, so the Shopping agent is measured only against its own labeled pack and its own checks.
