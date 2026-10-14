from app.agents import grounded_criteria, selected_criteria, guide_evidence, GuideChoice
from app.schemas import Criterion, Requirements

URL = "https://guide.example/mixers"


def test_guide_cannot_override_requested_power_or_invent_a_target():
    text = "For large batches choose a 900W motor. Compare RPM and warranty."
    req = Requirements(category="mixer grinder", budget_inr=6000, uses=[], must_haves=["Butterfly Rapid 750W"])
    found = [Criterion(name="Motor power", why="Strong motor", target="900W", source_url=URL,
                       evidence_quote="For large batches choose a 900W motor."),
             Criterion(name="Speed", why="Fast", target="30000 RPM", source_url=URL,
                       evidence_quote="Compare RPM and warranty.")]
    [criterion] = grounded_criteria(found, {URL: text}, req)
    assert criterion.target == "750W" and not criterion.advisory
    assert criterion.evidence_quote == "For large batches choose a 900W motor."


def test_guide_quote_keeps_model_context_and_rejects_misattribution():
    text = "Space One offers 55 hours of playback. Space One Pro offers 40 hours."
    req = Requirements(category="headphones", budget_inr=None, uses=[], must_haves=[])
    fabricated = Criterion(name="Battery", why="Long use", target="55 hours", source_url=URL,
                           evidence_quote="Space One Pro offers 55 hours of playback.")
    valid = Criterion(name="Battery", why="Long use", target="55 hours", source_url=URL,
                      evidence_quote="Space One offers 55 hours of playback.")
    [criterion] = grounded_criteria([fabricated, valid], {URL: text}, req)
    assert criterion.target == text.split(". ")[0] + "." and criterion.advisory


def test_a_citation_url_alone_does_not_prove_a_guide_claim():
    req = Requirements(category="shoes", budget_inr=3000, uses=[], must_haves=[])
    found = Criterion(name="Support", why="Comfort", target="Arch support", source_url=URL)
    assert grounded_criteria([found], {URL: "Arch support matters for running shoes."}, req) == []


def test_model_selects_source_ids_and_code_copies_the_original_context():
    text = "For large batches choose a 900W motor. Space One offers 55 hours of battery life."
    req = Requirements(category="mixer grinder", budget_inr=6000, uses=[], must_haves=["750W"])
    choices = [GuideChoice(name="Motor", evidence_id=1), GuideChoice(name="Battery life", evidence_id=2),
               GuideChoice(name="Motor", evidence_id=999), GuideChoice(name="Invented feature", evidence_id=1)]
    motor, battery = selected_criteria(choices, guide_evidence({URL: text}), req)
    assert motor.target == "750W" and not motor.advisory
    assert battery.target == "Space One offers 55 hours of battery life." and battery.advisory
    assert motor.source_url == battery.source_url == URL
