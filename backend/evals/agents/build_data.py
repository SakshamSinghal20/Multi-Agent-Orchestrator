"""Writes data/*.csv and data.jsonl: 30 answerable questions (truth computed here with the standard library, not the
app's code) and 10 the agent should decline (filters, joins, date ranges). Run once: python evals/agents/build_data.py"""
import csv, json, random, statistics
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).parent
rng = random.Random(7)
(HERE / "data").mkdir(exist_ok=True)
tables = {
    "employees": [["name", "department", "salary", "years", "city"]] + [
        [f"Emp{i}", rng.choice(["Engineering", "Sales", "HR", "Finance"]), str(rng.randrange(30000, 150000, 500)),
         str(rng.randrange(0, 20)), rng.choice(["Pune", "Delhi", "Bengaluru", "Chennai"])] for i in range(120)],
    "sales": [["order_id", "region", "product", "units", "revenue", "month"]] + [
        [f"O{i}", rng.choice(["North", "South", "East", "West"]), rng.choice(["Laptop", "Phone", "Tablet", "Monitor"]),
         str(u := rng.randrange(1, 20)), f"{u * rng.uniform(80, 1200):.2f}", rng.choice(["Jan", "Feb", "Mar", "Apr"])] for i in range(200)],
    "students": [["student", "class", "subject", "score", "attendance"]] + [
        [f"S{i}", rng.choice(["7A", "7B", "8A", "8B"]), rng.choice(["Maths", "Science", "English"]), str(rng.randrange(35, 100)),
         str(rng.randrange(60, 100))] for i in range(150)],
}
for name, rows in tables.items():
    with open(HERE / "data" / f"{name}.csv", "w", newline="") as f:
        csv.writer(f).writerows(rows)

OPS = {"count": len, "sum": sum, "mean": statistics.mean, "median": statistics.median, "min": min, "max": max}
def truth(table, op, column=None, group=None):
    head, body = tables[table][0], tables[table][1:]
    groups = defaultdict(list)
    for r in body:
        value = 1 if op == "count" else float(r[head.index(column)])
        groups[r[head.index(group)] if group else "All rows"].append(value)
    return {k: OPS[op](v) for k, v in groups.items()}

answerable = [
    ("employees", "What is the average salary by department in employees.csv?", "mean", "salary", "department"),
    ("employees", "How many employees are in each city in employees.csv?", "count", None, "city"),
    ("employees", "What is the maximum salary in employees.csv?", "max", "salary", None),
    ("employees", "What is the minimum salary in each department of employees.csv?", "min", "salary", "department"),
    ("employees", "Median years of experience by city in employees.csv", "median", "years", "city"),
    ("employees", "Total salary bill per department in employees.csv", "sum", "salary", "department"),
    ("employees", "How many rows are in employees.csv?", "count", None, None),
    ("employees", "What's the mean number of years by department in employees.csv?", "mean", "years", "department"),
    ("employees", "Highest years of experience in each city, from employees.csv", "max", "years", "city"),
    ("employees", "What is the median salary in employees.csv?", "median", "salary", None),
    ("sales", "What is the total revenue by region in sales.csv?", "sum", "revenue", "region"),
    ("sales", "How many orders per product are in sales.csv?", "count", None, "product"),
    ("sales", "Total units sold per product in sales.csv", "sum", "units", "product"),
    ("sales", "What is the average revenue per order by month in sales.csv?", "mean", "revenue", "month"),
    ("sales", "What's the largest single order revenue in sales.csv?", "max", "revenue", None),
    ("sales", "Median units per order for each region in sales.csv", "median", "units", "region"),
    ("sales", "What is the smallest revenue for each product in sales.csv?", "min", "revenue", "product"),
    ("sales", "Total revenue by month in sales.csv", "sum", "revenue", "month"),
    ("sales", "How many orders are in sales.csv?", "count", None, None),
    ("sales", "Average units per order in sales.csv", "mean", "units", None),
    ("students", "What is the average score by subject in students.csv?", "mean", "score", "subject"),
    ("students", "How many students are in each class in students.csv?", "count", None, "class"),
    ("students", "What is the highest score in each class in students.csv?", "max", "score", "class"),
    ("students", "Median attendance by class in students.csv", "median", "attendance", "class"),
    ("students", "What's the lowest score in students.csv?", "min", "score", None),
    ("students", "Average attendance per subject in students.csv", "mean", "attendance", "subject"),
    ("students", "Sum of scores by class in students.csv", "sum", "score", "class"),
    ("students", "Median score per subject in students.csv", "median", "score", "subject"),
    ("students", "How many records per subject are there in students.csv?", "count", None, "subject"),
    ("students", "What is the mean score in students.csv?", "mean", "score", None),
]
decline = [
    ("employees", "In employees.csv, what is the average salary of people in Pune with more than 5 years?"),
    ("employees", "In employees.csv, list the top 3 earners in Engineering."),
    ("employees", "In employees.csv, what percentage of employees are in Sales?"),
    ("sales", "In sales.csv, what was the revenue growth from January to March?"),
    ("sales", "In sales.csv, which orders had more than 10 units in the North region?"),
    ("sales", "Join sales.csv with employees.csv and show revenue per salesperson."),
    ("sales", "In sales.csv, what is the correlation between units and revenue?"),
    ("students", "In students.csv, which students scored above 90 in Maths?"),
    ("students", "In students.csv, what is the standard deviation of scores?"),
    ("students", "In students.csv, what is the average score of students with attendance below 75?"),
]
with open(HERE / "data.jsonl", "w") as f:
    for i, (t, q, op, col, grp) in enumerate(answerable, 1):
        f.write(json.dumps({"id": f"data-{i:02}", "table": t, "question": q, "expect": "answer",
                            "spec": {"operation": op, "column": col, "group": grp}, "truth": truth(t, op, col, grp)}) + "\n")
    for i, (t, q) in enumerate(decline, 31):
        f.write(json.dumps({"id": f"data-{i:02}", "table": t, "question": q, "expect": "decline"}) + "\n")
print("answerable", len(answerable), "decline", len(decline))
