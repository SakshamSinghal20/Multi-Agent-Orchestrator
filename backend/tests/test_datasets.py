import io
from openpyxl import Workbook
import pytest
from app.assistant import datasets


def test_upload_analysis_and_access(people, monkeypatch):
    owner, other = people
    chat = owner.post("/api/v1/chats").json()["id"]
    root = f"/api/v1/chats/{chat}/datasets"
    added = owner.post(root, params={"filename": "Placements.csv"},
                       content=b"Branch,Package\nCS,9\nEE,8\nCS,15\nEE,missing\n")
    assert added.status_code == 201
    data = added.json()
    assert data["row_count"] == 4
    path = root + "/" + data["name"]
    spec = {"operation": "median", "group": "Branch", "column": "Package"}
    output = owner.post(path + "/summary", json=spec).json()
    assert output["values"] == [{"label": "CS", "value": 12}, {"label": "EE", "value": 8}]
    assert output["skipped"] == 1
    monkeypatch.setattr(datasets, "ask_llm", lambda *_: datasets.Interpretation(calculation=spec, explanation=""))
    assert owner.post(path + "/ask", json={"question": "Median package by branch?"}).json() == output
    reply = owner.post(f"/api/v1/chats/{chat}/messages", json={"agent": "analyst", "content": "Median by branch?"})
    assert reply.status_code == 200 and "| CS | 12 |" in reply.text
    assert other.get(path).status_code == 404
    assert other.post(path + "/summary", json=spec).status_code == 404
    assert owner.post(path + "/summary", json={**spec, "column": "unknown"}).status_code == 422
    assert owner.post(root, params={"filename": "bad.csv"}, content=b"A,A\n1,2").status_code == 422


def test_workbook_sheet_selection():
    book = Workbook()
    sheet = book.create_sheet("Results")
    sheet.append(["Branch", "Package"])
    sheet.append(["CS", 12])
    stream = io.BytesIO()
    book.save(stream)
    assert datasets.read_upload("offers.xlsx", stream.getvalue(), "Results") == [["Branch", "Package"], ["CS", "12"]]
    with pytest.raises(ValueError, match="Worksheet not found"):
        datasets.read_upload("offers.xlsx", stream.getvalue(), "Missing")


def test_tables_are_named_without_their_fingerprint():
    from app.assistant.datasets import label, mentions
    stored = "employees-d37f1d77d744.csv"
    assert label(stored) == "employees.csv" and label("plain.csv") == "plain.csv"
    for message in ("average salary in employees.csv", "salary by city in Employees", "use employees-d37f1d77d744.csv"):
        assert mentions(message, stored), message
    assert not mentions("average salary in sales.csv", stored)
