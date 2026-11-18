from uuid import UUID

from sqlalchemy import text

from app import stores
from app.db import Plan, Run, Step
from app.research_history import check_one_watch


def test_comparison_and_recurring_watch(people, db, monkeypatch):
    owner, stranger = people
    ids = [owner.post("/api/v1/runs", json={"goal": "Find a pair of headphones"}).json()["id"] for _ in range(2)]
    offer = {"store": "amazon", "url": "https://amazon.in/example", "name": "Headphones X1", "price_inr": 1200}
    for id_ in ids:
        run = db.get(Run, UUID(id_))
        plan = Plan(run_id=run.id, version=1, summary="Headphones", model="test")
        db.add(plan)
        db.flush()
        run.plan_version = 1
        db.add(Step(plan_id=plan.id, run_id=run.id, position=1, step_key="research", summary="Listings",
                    tool="agent.research", arguments={}, status="COMPLETED", result={"candidates": [offer]}))
    db.commit()
    comparison = "/api/v1/research/comparison?" + "&".join("run_id=" + id_ for id_ in ids)
    assert [row["id"] for row in owner.get(comparison).json()] == ids
    assert stranger.get(comparison).status_code == 404
    body = {"run_id": ids[0], "name": offer["name"], "url": offer["url"], "target": 1000, "hours": 2}
    assert stranger.post("/api/v1/price-watches", json=body).status_code == 404
    assert owner.post("/api/v1/price-watches", json={**body, "name": "Other model"}).status_code == 422
    watch = owner.post("/api/v1/price-watches", json=body).json()["id"]
    path = "/api/v1/price-watches/" + watch
    assert stranger.get(path + "/history").status_code == 404
    assert stranger.post(path + "/stop").status_code == 404
    assert stranger.get("/api/v1/price-watches").json() == []
    for name, price in [(offer["name"], 1000), ("Headphones X2", 200), (offer["name"], 900),
                        (offer["name"], 1100), (offer["name"], 800)]:
        monkeypatch.setattr(stores, "search_store", lambda *args: [{**offer, "name": name, "price_inr": price}])
        db.execute(text("UPDATE price_watches SET next_check=now() WHERE id=:id"), {"id": watch})
        db.commit()
        assert check_one_watch()
        assert not check_one_watch()
    rows = owner.get(path + "/history").json()
    assert [r["alerted"] for r in reversed(rows)] == [True, False, False, False, True]
    assert rows[-2]["price"] is None
    assert owner.post(path + "/stop").json() == {"active": False}
    assert owner.get("/api/v1/price-watches").json()[0]["active"] is False
