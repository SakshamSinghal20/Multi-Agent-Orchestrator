# Chat agent

**What it does.** It answers from the model's own knowledge: explanations, writing, advice, maths and reasoning. It makes one streamed model call with a system prompt, the recent conversation (up to 12,000 characters) and the message. It has no tools: no web, no code, no files. Code: [chat_agent.py](../../backend/app/assistant/chat_agent.py), prompt: [chat.md](../../backend/prompts/chat.md).

**How we tested it.** 60 questions drawn at random (seed 42) from **MMLU-Pro**, the harder 10-option successor to MMLU, across 10 subjects ([mmlu_pro.jsonl](../../backend/evals/agents/mmlu_pro.jsonl)).
- We used MMLU-Pro's standard chain-of-thought instruction ("…finish your answer with 'the answer is (X)'").
- Grading is an exact letter match; no model does the judging.
- Every answer came from **gpt-oss-120b on Groq's free tier, with no fallback**, spaced to stay under 8,000 tokens a minute.

Raw results: [results/chat.jsonl](results/chat.jsonl).

## Accuracy
| | Result | 95% CI |
|---|---|---|
| **Overall** | **43 / 60 (71.7%)** | 59.2–81.5% |
| Empty reply | 0 / 60 | 0–6.0% |
| Answer letter not found | 1 / 60 | |

By subject: math 9/9, physics 4/4, health 6/7, philosophy 5/6, business 3/4, psychology 7/10, history 3/5, law 2/4, economics 3/7, chemistry 1/4.

**Industry reference** ([sources](sources.md)):
| System | MMLU-Pro |
|---|---|
| Top frontier models (Vals AI, Sep 2026) | 91–92% |
| GPT-5.6 Sol | 89.1% |
| gpt-oss-120b, self-reported (high reasoning) | 90.0% |
| **Our Chat agent, gpt-oss-120b on the free tier** | **71.7%** (95% CI 59–81%) |

**Same agent when the backup model was allowed** ([mixed-model-run](results/mixed-model-run/chat.jsonl)): 39 of 60 (65%), with 54 of 60 answered by gpt-oss-20b and 3 empty replies. Putting every question on the 120b model added about 7 points and removed the empty replies.

## Efficiency
| Measure | Ours | Reference |
|---|---|---|
| Time to first word | p50 **1.41 s**, p95 4.84 s | Groq gpt-oss-120b, time to first answer token: 1.24–4.9 s (Artificial Analysis) |
| Full answer | p50 1.74 s, p95 4.96 s | |
| Tokens per question | 1,105 average (p95 2,274), of which about 379 are hidden reasoning | |

## Where it breaks
1. **It claims to have run code** when the router falls back to it under rate limits ("the script runs without errors"). Its prompt tells it it can't browse, but not that it can't run code (25 Nov end-to-end test).
2. **Empty replies when the smaller model answers.** With the backup model allowed, 3 of 60 answers had no text, and they're saved as finished replies. The 120b-only run had none.
3. **Weak in knowledge-heavy subjects.** Chemistry 1/4, economics 3/7 and law 2/4, against math 9/9 and physics 4/4.

## Why accuracy is lower than the industry figure (71.7% vs 90%)
1. **Short reasoning.** The app doesn't set `reasoning_effort`, so Groq's default applies. Answers averaged only **379 hidden reasoning tokens**. The published 90% uses high reasoning, which typically spends several thousand tokens per question. On MMLU the model card shows 85.9% (low), 88.0% (medium) and 90.0% (high), and the gap is larger on the harder MMLU-Pro. That much reasoning doesn't fit the free tier's 8,000 tokens a minute.
2. **The prompt is a general assistant, not an exam setup.** The system prompt asks for short, direct answers ("Answer the question that was asked, directly"), which pushes against long working-out.
3. **Small sample.** 60 questions give an error bar of about ±11 points, and one subject (chemistry 1/4) moves the total.
