"""Owner-scoped historical research evidence and recurring retailer price checks."""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, text

from app import stores
from app.auth import current_owner, require_run_owner
from app.db import Plan, Run, SessionLocal, Step
from app.evidence import product_identity
from app.tools import Offer

router = APIRouter(prefix="/api/v1")


def saved_results(db, run_id):
    run = db.get(Run, run_id)
    require_run_owner(run)
    rows = db.execute(select(Step.tool, Step.result).join(Plan, Plan.id == Step.plan_id).where(
        Plan.run_id == run.id, Plan.version == run.plan_version, Step.status == "COMPLETED",
        Step.tool.in_(("agent.research", "agent.price", "agent.review", "agent.specs", "agent.decision"))
    ).order_by(Step.position))
    return {"id": run.id, "goal": run.goal, "created_at": run.created_at,
            "steps": [{"tool": tool, "result": result, "status": "COMPLETED"} for tool, result in rows if result]}


@router.get("/research/comparison")
def compare(run_id: list[UUID] = Query(min_length=2, max_length=3)):
    if len(set(run_id)) != len(run_id):
        raise HTTPException(422, "Choose distinct runs")
    with SessionLocal() as db:
        return [saved_results(db, id_) for id_ in run_id]


class WatchIn(BaseModel):
    run_id: UUID
    name: str = Field(min_length=1, max_length=2000)
    url: str = Field(min_length=1, max_length=8192)
    target: float = Field(gt=0, allow_inf_nan=False)
    hours: int = Field(ge=1, le=168)


@router.post("/price-watches", status_code=201)
def create_watch(body: WatchIn):
    with SessionLocal() as db:
        steps = saved_results(db, body.run_id)["steps"]
        offers = []
        for step in steps:
            result = step["result"]
            offers.extend(result.get("candidates", []))
            for row in result.get("prices", []):
                offers.extend(row.get("matched_offers", []))
                offers.append(row.get("cheapest"))
        match = next((o for o in offers if o and o.get("name") == body.name and o.get("url") == body.url
                      and o.get("store") in stores.STORES), None)
        if not match:
            raise HTTPException(422, "Choose a saved retailer listing from this run")
        watch_id = db.scalar(text("""INSERT INTO price_watches(run_id,name,store,url,target,hours)
            VALUES (:run_id,:name,:store,:url,:target,:hours) RETURNING id"""),
            {**body.model_dump(), "store": match["store"]})
        db.commit()
        return {"id": watch_id}


@router.get("/price-watches")
def list_watches():
    with SessionLocal() as db:
        return db.execute(text("""SELECT w.*, c.price AS latest_price, c.outcome, c.alerted, c.checked_at,
                   a.checked_at AS last_alert_at, a.price AS last_alert_price
            FROM price_watches w JOIN runs r ON r.id=w.run_id
            LEFT JOIN LATERAL (SELECT * FROM price_checks WHERE watch_id=w.id ORDER BY id DESC LIMIT 1) c ON true
            LEFT JOIN LATERAL (SELECT checked_at,price FROM price_checks WHERE watch_id=w.id AND alerted
                               ORDER BY id DESC LIMIT 1) a ON true
            WHERE r.owner=:owner ORDER BY w.active DESC,w.next_check,w.id"""), {"owner": current_owner()}).mappings().all()


def owned_watch(db, watch_id):
    if not db.scalar(text("""SELECT w.id FROM price_watches w JOIN runs r ON r.id=w.run_id
        WHERE w.id=:id AND r.owner=:owner"""), {"id": watch_id, "owner": current_owner()}):
        raise HTTPException(404, "Watch not found")


@router.get("/price-watches/{watch_id}/history")
def watch_history(watch_id: UUID, offset: int = Query(0, ge=0)):
    with SessionLocal() as db:
        owned_watch(db, watch_id)
        return db.execute(text("""SELECT checked_at,price,alerted,outcome FROM price_checks
            WHERE watch_id=:id ORDER BY id DESC LIMIT 100 OFFSET :offset"""),
            {"id": watch_id, "offset": offset}).mappings().all()


@router.post("/price-watches/{watch_id}/stop")
def stop_watch(watch_id: UUID):
    with SessionLocal() as db:
        owned_watch(db, watch_id)
        db.execute(text("UPDATE price_watches SET active=false WHERE id=:id"), {"id": watch_id})
        db.commit()
        return {"active": False}


def check_one_watch():
    """The row lock covers one bounded retailer lookup and its atomic history/schedule update."""
    with SessionLocal() as db:
        watch = db.execute(text("""SELECT * FROM price_watches WHERE active AND next_check<=now()
            ORDER BY next_check,id LIMIT 1 FOR UPDATE SKIP LOCKED""")).mappings().first()
        if not watch:
            return False
        price = None
        try:
            listings = stores.search_store(watch.store, stores.short_name(watch.name))
            for listing in listings:
                if listing["url"] == watch.url and product_identity(listing["name"]) == product_identity(watch.name):
                    price = Offer.model_validate(listing).price_inr
                    break
            outcome = "observed" if price is not None else "listing unavailable"
        except Exception:
            outcome = "retailer check failed"
        below = watch.below if price is None else price <= watch.target
        now = datetime.now(timezone.utc)
        db.execute(text("""INSERT INTO price_checks(watch_id,checked_at,price,alerted,outcome)
            VALUES (:id,:now,:price,:alerted,:outcome)"""), {"id": watch.id, "now": now, "price": price,
            "alerted": below and not watch.below, "outcome": outcome})
        db.execute(text("UPDATE price_watches SET below=:below,next_check=:due WHERE id=:id"),
                   {"id": watch.id, "below": below, "due": now + timedelta(hours=watch.hours)})
        db.commit()
        return True
