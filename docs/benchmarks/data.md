# Data agent (spreadsheet analyst)

**What it does.** It answers questions about CSV or Excel tables attached to a chat.
- It picks the table: by filename when the message names one, or the only table when there's just one.
- One structured model call turns the question into a single calculation: count, sum, mean, median, minimum or maximum, optionally grouped by one column.
- **Python does the arithmetic,** so the model never computes numbers itself.
- It answers with a Markdown table.
- Anything that needs filters, joins, date ranges or other statistics should be declined.

Code: [datasets.py](../../backend/app/assistant/datasets.py).

**How we tested it.** 40 questions over three tables (employees 120 rows, sales 200, students 150): 30 answerable and 10 it should decline. The true answer to every answerable question was computed separately with the Python standard library, not with the app's code ([build_data.py](../../backend/evals/agents/build_data.py)). Answers are graded by exact number comparison, with no model judging. Every model call went to gpt-oss-120b, with no fallback. Raw results: [results/data.jsonl](results/data.jsonl).

## Accuracy
| | Result | 95% CI |
|---|---|---|
| **Overall** | **38 / 40 (95%)** | 83.5–98.6% |
| Answerable questions, every group's value exact | **30 / 30 (100%)** | 88.7–100% |
| Correctly declined an unsupported question | 8 / 10 (80%) | 49–94% |
| Wrong number given | **0 / 40** | |

**Industry reference.** On the BIRD text-to-SQL benchmark, humans score 92.96% and the best system 81.67% (Sept 2025). The best single open model scores 71.83% ([source](sources.md)). BIRD is far harder: free-form SQL over large multi-table databases. The comparison shows the design choice, not like-for-like skill: by allowing only six fixed operations, our agent avoids nearly every way text-to-SQL gets numbers wrong.

## Efficiency
| Measure | Ours |
|---|---|
| Latency | p50 **0.95 s**, p95 1.40 s |
| Tokens per question | 803 average (p95 912) |
| Model | gpt-oss-120b for all 38 that made a model call (no fallback); the other 2 asked which table without one |

## Where it breaks
1. **The table picker matches table names inside the question's own words.** "In employees.csv, what percentage of employees are in **Sales**?" contains the word "sales", which matches `sales.csv`. The agent sees two tables named and asks "Which table should I use?" ([datasets.py:232](../../backend/app/assistant/datasets.py#L232)).
2. **It asks which table instead of declining a join.** "Join sales.csv with employees.csv…" got "Which table should I use?" rather than an explanation that joins aren't supported.
3. **It rounds what it shows.** 8 of the 30 correct answers (26.7%) are displayed rounded to 6 significant digits; for example, 281,170.89 shows as 281171. That's the `:g` format in [datasets.py](../../backend/app/assistant/datasets.py). The values are right, but the table hides the cents.
4. **Two sheets from one workbook look identical.** Both are labelled `sales.csv`, so neither can be picked by name (found in the 25 Nov end-to-end test).
5. **A decline is saved as a failed reply.** After a reload the user sees "This reply failed. Send the message again", and the explanation is gone.
6. **Narrow scope by design:** no filters, percentages, top-N, correlation or standard deviation. These are declined, which is correct, but every such question goes unanswered.

## Why accuracy isn't 100%
Neither miss comes from the model or the free tier. Both are the keyword-based table picker. The model's part, turning a question into one calculation, was right 30 times out of 30.
