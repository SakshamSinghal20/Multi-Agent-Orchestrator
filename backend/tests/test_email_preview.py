"""Approval binds the recipient and content that SMTP will deliver."""
import pytest
from sqlalchemy import select

from app import tools
from app.db import Notification, Plan, Run, Step
from app.tools import Call, EmailArgs, NonRetryableToolError


DECISION = {
    "pick": {"name": "Sony headphones", "price_inr": 12000, "store": "amazon",
             "url": "https://amazon.in/headphones", "why": "Fits the stated budget"},
    "runners_up": [], "caveats": ["Check fit before buying"], "issues": [],
}


@pytest.fixture
def email_run(db):
    run = Run(owner="local", goal="Find headphones under INR 15000 and email the recommendation", context={},
              status="AWAITING_APPROVAL", state_version=1, plan_version=1)
    db.add(run)
    db.flush()
    plan = Plan(run_id=run.id, version=1, summary="Headphones", model="fixture",
                requirements={"category": "headphones", "budget_inr": 15000,
                              "uses": [], "must_haves": [], "email_allowed": True})
    db.add(plan)
    db.flush()
    decision = Step(plan_id=plan.id, run_id=run.id, position=1, step_key="decision", depends_on=[],
                    summary="Choose", tool="agent.decision", arguments={}, status="COMPLETED", result=DECISION)
    email = Step(plan_id=plan.id, run_id=run.id, position=2, step_key="email", depends_on=["decision"],
                 summary="Email", tool="notify.email", arguments={"subject": "Your headphones"},
                 status="AWAITING_APPROVAL")
    db.add_all([decision, email])
    db.commit()
    return run, plan, decision, email


@pytest.fixture
def smtp_outbox(monkeypatch):
    sent = []
    class SMTP:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def send_message(self, message): sent.append(message)
    monkeypatch.setattr(tools.smtplib, "SMTP", SMTP)
    monkeypatch.delenv("AUTH_MODE", raising=False)
    return sent


def call_for(email_run):
    run, plan, decision, email = email_run
    return Call(run_id=run.id, step_id=email.id, input={"agent.decision": decision.result},
                requirements=plan.requirements)


def test_aborted_run_cannot_deliver_email(db, email_run, smtp_outbox):
    run, _, _, email = email_run
    run.status = "ABORTED"
    db.commit()
    with pytest.raises(NonRetryableToolError, match="cancel|aborted|ABORTED"):
        tools.send_email(EmailArgs(**email.arguments), call_for(email_run))
    assert not smtp_outbox
    assert db.scalar(select(Notification).where(Notification.step_id == email.id)) is None


def test_preview_contains_exact_saved_content(db, email_run):
    from app.email_preview import build_preview
    run, _, _, email = email_run
    preview = build_preview(db, run)
    assert preview["step_id"] == str(email.id)
    assert preview["to"] == tools.settings.notify_email
    assert preview["subject"] == "Your headphones"
    assert preview["body"] == (
        "Recommended headphones (budget ₹15,000):\n\nSony headphones\n"
        "₹12,000 on amazon: https://amazon.in/headphones\n\nWhy: Fits the stated budget\n\n"
        "Before you buy:\n- Check fit before buying\n")
    assert len(preview["digest"]) == 64


def approve(db, email_run):
    from app.email_preview import build_preview
    run, _, _, email = email_run
    preview = build_preview(db, run)
    run.context = {"email_approvals": {str(email.id): preview}}
    run.status = "EXECUTING"
    db.commit()
    return preview


def test_send_delivers_the_approved_preview(db, email_run, smtp_outbox):
    preview = approve(db, email_run)
    tools.send_email(EmailArgs(subject="caller cannot rewrite approved subject"), call_for(email_run))
    assert len(smtp_outbox) == 1
    assert smtp_outbox[0]["To"] == preview["to"]
    assert smtp_outbox[0]["Subject"] == preview["subject"]
    assert smtp_outbox[0].get_content() == preview["body"]


@pytest.mark.parametrize("change", ["subject", "decision", "requirements", "recipient", "stored-body"])
def test_changed_email_requires_fresh_approval(db, email_run, smtp_outbox, monkeypatch, change):
    preview = approve(db, email_run)
    run, plan, decision, email = email_run
    if change == "subject": email.arguments = {"subject": "Changed subject"}
    elif change == "decision": decision.result = {**DECISION, "caveats": ["Changed caveat"]}
    elif change == "requirements": plan.requirements = {**plan.requirements, "category": "earbuds"}
    elif change == "recipient": monkeypatch.setattr(tools, "settings", __import__("dataclasses").replace(
        tools.settings, notify_email="different@example.com"))
    else:
        run.context = {"email_approvals": {str(email.id): {**preview, "body": "Unapproved body"}}}
    db.commit()
    with pytest.raises(NonRetryableToolError, match="approval|preview"):
        tools.send_email(EmailArgs(**email.arguments), call_for(email_run))
    assert not smtp_outbox


def test_accounts_delivery_requires_saved_approval(db, email_run, smtp_outbox, monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "accounts")
    with pytest.raises(NonRetryableToolError, match="approval"):
        tools.send_email(EmailArgs(subject="Your headphones"), call_for(email_run))
    assert not smtp_outbox


def test_old_unsent_notification_cannot_override_approved_preview(db, email_run, smtp_outbox):
    preview = approve(db, email_run)
    run, _, _, email = email_run
    db.add(Notification(run_id=run.id, step_id=email.id, to_address=preview["to"],
                        subject="An earlier unapproved subject", body="An earlier unapproved body"))
    db.commit()
    with pytest.raises(NonRetryableToolError, match="approval|preview"):
        tools.send_email(EmailArgs(**email.arguments), call_for(email_run))
    assert not smtp_outbox


def test_cancel_during_smtp_connection_prevents_delivery(db, email_run, smtp_outbox, monkeypatch):
    real_smtp = tools.smtplib.SMTP
    def connect(*args, **kwargs):
        run, _, _, _ = email_run
        run.status = "ABORTED"
        db.commit()
        return real_smtp(*args, **kwargs)
    monkeypatch.setattr(tools.smtplib, "SMTP", connect)
    with pytest.raises(NonRetryableToolError, match="aborted"):
        tools.send_email(EmailArgs(subject="Your headphones"), call_for(email_run))
    assert not smtp_outbox
