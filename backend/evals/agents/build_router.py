"""Writes router.jsonl: 100 hand-labeled messages. context: none | docs (the three benchmark PDFs attached) | tables
(the three benchmark CSVs attached). Run once: python evals/agents/build_router.py"""
import json
from pathlib import Path

chat = ["Explain the difference between a process and a thread.", "Write a polite email declining a meeting invitation.",
        "What is the Pythagorean theorem?", "Give me five name ideas for a bakery.", "How do vaccines train the immune system?",
        "Summarise the plot of Romeo and Juliet in three lines.", "What does 'opportunity cost' mean?",
        "Translate 'where is the station' into French.", "Help me structure a 10-minute talk on climate adaptation.",
        "Is it better to rent or buy a house? Give me the trade-offs.", "What's 15% of 4,280?", "Explain recursion to a 10-year-old.",
        "Write a haiku about Mumbai traffic.", "What are the SOLID principles?", "Suggest a weekly workout plan for a beginner.",
        "How does compound interest work?", "What is the difference between affect and effect?",
        "Rewrite this sentence to sound more formal: we gotta finish this by friday.", "Why is the sky blue?",
        "Brainstorm titles for a blog post about remote work."]
search = ["What is the current repo rate set by the RBI?", "Who won yesterday's IPL match?", "What's the weather in Chennai today?",
          "What is the latest version of Node.js?", "What is the price of the Samsung Galaxy S26 in India?",
          "Latest news on the Chandrayaan programme", "When is the next Apple product launch event?",
          "What is the current USD to INR exchange rate?", "Who is the current Chief Justice of India?",
          "What are today's top headlines in technology?", "What did the Union Budget announce for startups this year?",
          "Is there a train strike in Bengaluru this week?", "What's the box office collection of the latest Shah Rukh Khan film?",
          "Current Sensex level", "What are the opening hours of the National Museum in Delhi this weekend?",
          "Which team leads the Premier League table right now?", "Has OpenAI released a new model this month?",
          "What is the petrol price in Pune today?", "What are the new UPI transaction limits announced recently?",
          "Who won the most recent Nobel Prize in Physics?"]
code = ["Write a Python script that renames files in a folder by their modification date.", "Build a simple to-do app in React.",
        "Fix this error: TypeError: 'NoneType' object is not subscriptable in my parser.", "Write a Go program that counts words in a file and run it.",
        "Create a SQL schema for a library management system and test it with sqlite.", "Implement binary search in Java and test it.",
        "Write unit tests for a function that validates Indian PAN numbers.", "Make a landing page in HTML and CSS for a coffee shop.",
        "Write a bash script that backs up a directory into a dated tar file.", "Convert this JavaScript function to TypeScript and check it compiles.",
        "Write a C program that reverses a linked list and run it.", "Create a Python CLI that converts CSV to JSON.",
        "Benchmark list comprehension vs a for loop in Python.", "Write a regex that matches Indian mobile numbers and test it.",
        "Refactor the code you wrote earlier into smaller functions.", "Implement a LRU cache in Python with tests.",
        "Generate a Fibonacci sequence up to 1000 in Rust.", "Write a Node script that parses a log file and prints error counts.",
        "Build a tic-tac-toe game playable in the browser.", "Write a function to check if a string is a palindrome and run some tests."]
docs_q = ["How many attention heads does the Transformer use?", "What BLEU score did they get on English-German?",
          "Which generator model does RAG use?", "What are the four functions in the AI risk framework?",
          "Summarise the main contribution of the RAG paper.", "What hardware was the Transformer trained on?",
          "What does the framework say about bias?", "How is the document index built in RAG?",
          "What are the characteristics of trustworthy AI according to the document?", "What learning rate schedule is described?"]
docs_other = [("Write a haiku about rain.", "chat"), ("What is today's weather in Delhi?", "search"),
              ("Write a Python function to merge two sorted lists and test it.", "code"), ("What's 12 times 17?", "chat"),
              ("Who won the last cricket World Cup final?", "search")]
tables_q = ["What is the average salary by department?", "How many orders are in the sales table?",
            "What is the total revenue by region?", "Which subject has the highest median score?", "What is the maximum salary?",
            "Total units sold per product", "Average attendance by class in the students table",
            "What's the minimum revenue for an order?", "Count employees per city", "Sum of revenue by month"]
tables_other = [("Explain what a median is.", "chat"), ("What is the current inflation rate in India?", "search"),
                ("Write a Python script that reads a CSV and plots a bar chart.", "code"),
                ("Give me tips for presenting data to executives.", "chat"), ("Latest news about the Indian stock market", "search")]
follow = [
    ([["human", "Who won the 2024 T20 World Cup?"], ["ai", "India won the 2024 T20 World Cup [1]."]], "search", "And who was player of the match?", "search"),
    ([["human", "Write a Python fizzbuzz and run it."], ["ai", "I wrote fizzbuzz.py and ran it; it prints 1 to 100."]], "code", "Now make it go to 50 instead.", "code"),
    ([["human", "Explain what an API is."], ["ai", "An API is a contract that lets programs talk to each other."]], "chat", "Can you give a real-world analogy?", "chat"),
    ([["human", "What's the weather in Pune today?"], ["ai", "Pune is 29°C and sunny today [1]."]], "search", "And in Mumbai?", "search"),
    ([["human", "Build a React counter app."], ["ai", "I built App.js and index.js; open the Preview."]], "code", "Add a reset button.", "code"),
    ([["human", "Write a short poem about the sea."], ["ai", "Waves fold silver into sand..."]], "chat", "Make it rhyme.", "chat"),
    ([["human", "What is the price of the iPhone 17 in India?"], ["ai", "It starts at ₹79,900 [1]."]], "search", "How about the Pro model?", "search"),
    ([["human", "Write a Go program that sums numbers from a file."], ["ai", "I wrote sum.go and ran it on numbers.txt."]], "code", "The output is wrong for negative numbers, fix it.", "code"),
    ([["human", "Give me tips for a job interview."], ["ai", "Research the company, prepare stories..."]], "chat", "What should I wear?", "chat"),
    ([["human", "Latest news on the RBI policy?"], ["ai", "The RBI held the repo rate at 5.5% [1]."]], "search", "What did they say about inflation?", "search"),
]
rows = ([{"message": m, "label": "chat", "context": "none"} for m in chat]
        + [{"message": m, "label": "search", "context": "none"} for m in search]
        + [{"message": m, "label": "code", "context": "none"} for m in code]
        + [{"message": m, "label": "docs", "context": "docs"} for m in docs_q]
        + [{"message": m, "label": l, "context": "docs"} for m, l in docs_other]
        + [{"message": m, "label": "analyst", "context": "tables"} for m in tables_q]
        + [{"message": m, "label": l, "context": "tables"} for m, l in tables_other]
        + [{"message": m, "label": l, "context": "none", "history": h, "previous": p} for h, p, m, l in follow])
assert len(rows) == 100
with open(Path(__file__).with_name("router.jsonl"), "w") as f:
    for i, r in enumerate(rows, 1):
        f.write(json.dumps({"id": f"router-{i:03}", **r}, ensure_ascii=False) + "\n")
print(len(rows))
