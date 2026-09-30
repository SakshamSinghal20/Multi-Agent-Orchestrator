"""Local demonstration receiver. Run with `uvicorn app.inbox:app --port 8001`."""

import uuid

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db import InboxDelivery, SessionLocal

app = FastAPI(title="Local Inbox")


class DeliveryIn(BaseModel):
    delivery_key: uuid.UUID
    run_id: uuid.UUID
    message: str = Field(min_length=1, max_length=2000)


@app.post("/deliveries")
def accept_delivery(body: DeliveryIn):
    with SessionLocal() as db:
        delivery = db.execute(select(InboxDelivery).where(
            InboxDelivery.delivery_key == body.delivery_key)).scalar_one_or_none()
        if delivery is None:
            delivery = InboxDelivery(delivery_key=body.delivery_key, run_id=body.run_id,
                                     message=body.message)
            db.add(delivery)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                delivery = db.execute(select(InboxDelivery).where(
                    InboxDelivery.delivery_key == body.delivery_key)).scalar_one()
        if delivery.run_id != body.run_id or delivery.message != body.message:
            raise HTTPException(status_code=409, detail="Delivery key already belongs to another payload")
        return {"id": str(delivery.id), "delivery_key": str(delivery.delivery_key)}
