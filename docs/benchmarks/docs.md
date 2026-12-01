# Docs agent (questions about attached PDFs)

**What it does.** It answers questions about the PDFs attached to a chat and cites pages.
- **When a PDF is attached:** its text is split into passages of about 180 words that never cross a page. Each passage is embedded locally with bge-small-en-v1.5 and stored in Postgres (pgvector).
- **When a question comes in:** it is embedded the same way, and the 6 closest passages go to the model. A short follow-up is also searched together with the previous question.
- **The answer** cites [1]…[6], and each citation opens the PDF at its page.

Code: [document_agent.py](../../backend/app/assistant/document_agent.py), [documents.py](../../backend/app/assistant/documents.py).

**How we tested it.** 40 questions over three real public PDFs attached to one chat: "Attention Is All You Need" (15 pages), the RAG paper by Lewis et al. (19 pages) and the NIST AI Risk Management Framework 1.0 (48 pages). Each question has a gold answer and the page(s) where it appears, checked against the PDF text ([docs.jsonl](../../backend/evals/agents/docs.jsonl)). We measured three things:
- **Retrieval:** whether a gold page was among the 6 passages. Pure code; no model.
- **The answer:** graded with SimpleQA's official grading prompt, by gpt-oss-120b.
- **The citation:** whether any cited source is a gold page.

Raw results: [results/docs.jsonl](results/docs.jsonl).

## Accuracy
| | Result | 95% CI |
|---|---|---|
| **Correct answer** | **34 / 40 (85.0%)** | 70.9–92.9% |
| Retrieval found a gold page (recall@6) | 37 / 40 (92.5%) | 80.1–97.4% |
| Cited a gold page | 33 / 40 (82.5%) | 68.1–91.3% |
| Wrong answer / said not found / grader call failed | 4 / 1 / 1 | |
| Empty answers | 0 / 40 | |

**Industry reference.** On Meta's CRAG benchmark (NeurIPS 2024), the best LLMs alone score ≤ 34%. Straightforward RAG scores 44%, and the best industry RAG systems answer 63% of questions without hallucinating ([source](sources.md)). CRAG uses open web and knowledge-graph sources, which is harder than three fixed PDFs, so our 85% isn't like for like. It does show that the retrieval design works on documents of this size.

## Efficiency
| Measure | Ours | Reference |
|---|---|---|
| Time to first word | p50 **1.08 s**, p95 4.60 s | Groq gpt-oss-120b, time to first answer token: 1.24–4.9 s (Artificial Analysis, 10k-token input) |
| Full answer | p50 1.27 s, p95 5.02 s | |
| Tokens per question | 2,180 average (p95 2,697) | |
| Model | gpt-oss-120b for every answer and every grade (no fallback) | |
| Indexing | one-off, local, no model tokens | |

## Where it breaks
1. **Numbers read from a flattened table (4 of 6 misses).** Text extraction turns tables into plain rows of numbers. The RAG paper has a main results table and an ablation table with the same column names, and the model read the wrong one. In the Transformer paper it read a neighbouring value:
   - Natural Questions: 44.0 given, gold 44.5;
   - FEVER: 43.5 given, gold 72.5;
   - TriviaQA: 55.8 given, gold 56.8;
   - WMT English–French (Transformer paper): 41.0 given, gold 41.8.
2. **Retrieval misses (2 of 6).**
   - "Which component is kept fixed during training?" The answer is a single sentence in a dense methods section, and the six closest passages missed it.
   - The NIST "three groups" question: the answer sits in a figure caption on page 5 and a sentence on page 10, and neither was retrieved.
3. **Scanned PDFs are refused,** because there's no OCR. Limits are 20 MB, 300 pages and 10 PDFs per chat (tested 25 Nov).

## Why accuracy is lower than a frontier RAG system
1. **Only 6 passages of about 180 words reach the model** ([document_agent.py](../../backend/app/assistant/document_agent.py) `PASSAGES = 6`). That limit exists to fit Groq's free tier of 8,000 tokens a minute; an answer already averages 2,185 tokens. Commercial RAG systems typically re-rank 20–50 candidates.
2. **No table-aware extraction.** The text layer loses row and column structure, so numbers from two tables look alike.
3. **A small local embedding model** (bge-small, 384 dimensions, BEIR nDCG@10 about 0.52). It was chosen because it's free and runs locally. Larger hosted embedders are more accurate but cost money per call.
4. **Pacing.** Spacing calls under 8,000 tokens a minute is what makes the p95 response time 5 s, even though the median is 1.27 s.
