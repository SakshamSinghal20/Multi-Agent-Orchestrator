# Router

**What it does.** Every message sent on "Auto" passes through the router before any agent sees it. The router makes one structured model call and picks one of five agents: Chat, Search, Code, Docs or Data. Docs and Data are offered only when the chat actually has PDFs or tables attached. The model also sees the last two turns, so a follow-up stays with the agent that answered before. Deep is never picked automatically, because it needs the user to confirm a plan. Code: [registry.py](../../backend/app/assistant/registry.py).

**How we tested it.** 100 hand-labelled messages ([router.jsonl](../../backend/evals/agents/router.jsonl)), run through the real `route()` function:
- 20 Chat, 20 Search and 20 Code messages in a plain chat;
- 15 in a chat with three PDFs attached (10 about the PDFs, 5 unrelated);
- 15 in a chat with three tables attached (10 about the tables, 5 unrelated);
- 10 follow-ups that come with the earlier conversation.

Every call went to gpt-oss-120b on Groq's free tier, with no fallback, spaced to stay under its limit of 8,000 tokens a minute. Raw results: [results/router.jsonl](results/router.jsonl).

## Accuracy
| | Result | 95% CI |
|---|---|---|
| Correct agent | **100 / 100 (100%)** | 96.3–100% |
| Routing call failed | 0 / 100 | 0–3.7% |

Every row of the confusion matrix is on the diagonal: chat 27/27, search 28/28, code 25/25, docs 10/10, data 10/10. All 10 follow-ups stayed with the right agent. With PDFs or tables attached, unrelated messages still went to Chat, Search or Code.

**Industry reference.** Zero-shot LLM intent classification on CLINC150 scores about 89%, tied with a fully supervised classifier at 88.5% ([source](sources.md)). That task has 150 intents and ours has 5, so ours is far easier. Read the comparison as "our router is at the ceiling for its task", not as "better than the industry".

## Efficiency
| Measure | Ours |
|---|---|
| Added delay before every Auto reply | p50 **0.61 s**, p95 1.28 s |
| Tokens per routing decision | 613 average (p95 774) |
| Model | gpt-oss-120b for all 100 (no fallback) |

The routing call alone uses about 600 tokens. Under Groq's free limit of 8,000 tokens a minute, routing by itself caps a model at about 13 messages a minute, before any agent has written a word.

## Where it breaks
The router never misroutes when a model can answer; it breaks when none can. If every model in the chain fails, `route()` quietly answers "chat" ([registry.py:56](../../backend/app/assistant/registry.py#L56)). On the free tier this happens when both Groq models are over their per-minute limit and the Ollama fallback isn't running.

- **Seen on 25 Nov (end-to-end test):** right after a Code-agent tool loop used up the minute's budget, **3 of 6 coding requests in a row went to Chat**. Chat then said "Now the script runs without errors" when nothing had run, because its prompt never tells it that it can't run code.
- **Why this benchmark shows 0 such failures:** requests were spaced to stay under the limit. The 100% is the router's quality, not its reliability under load.

## Why production accuracy can be lower than 100%
1. **It doesn't wait out rate limits.** A 429 reply goes straight to the next model, then to the silent Chat fallback ([llm.py:39](../../backend/app/llm.py#L39)). The model's choice is never the problem; capacity is.
2. **The fallback is silent.** The user isn't told the router failed, and Chat answers anyway.
3. **Small sample of follow-ups.** Only 10 were tested, so their 95% CI is 69–100%.
