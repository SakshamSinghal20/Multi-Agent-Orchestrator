import pytest

from app.constraints import constrain_requirements, email_allowed, explicit_budget
from app.schemas import Requirements


@pytest.mark.parametrize("text, amount", [
    ("Gaming laptop under INR 1 in India", 1),
    ("Running shoes under INR 3000 for daily 5 km runs", 3000),
    ("Laptop under ₹1 lakh with 16 GB RAM", 100000),
    ("Laptop budget of Rs. 1,00,000", 100000),
    ("under 35k", 35000),
    ("budget: 1.5 lac", 150000),
    ("within 2 crores", 20000000),
    ("shoes under 3 thousand rupees", 3000),
    ("under ₹0.50", 0.5),
    ("Find 16 GB RAM and a 512 GB laptop", None),
    ("I have no budget limit; find headphones", None),
    ("Find a laptop below 2 kg and headphones under 200 g", None),
])
def test_numeric_budget_formats_and_non_price_numbers(text, amount):
    assert explicit_budget(text) == amount


@pytest.mark.parametrize("text", ["under INR 0", "under Rs -1", "under five thousand rupees",
                                      "under twenty thousand rupees",
                                      "budget INR 3000 or INR 4000"])
def test_invalid_or_conflicting_budgets_need_clarification(text):
    with pytest.raises(ValueError):
        explicit_budget(text)


@pytest.mark.parametrize("text", ["Do not email", "don't email me", "don’t send me an email",
                                    "No email please", "compare without email", "Never send any email",
                                    "Do not send the recommendation via email"])
def test_email_opt_out(text):
    assert email_allowed(text) is False


def test_model_cannot_invent_a_budget_or_reenable_email():
    req = Requirements(category="shoes", budget_inr=100000, uses=[], must_haves=[])
    actual = constrain_requirements("Compare shoes here without email", req)
    assert actual.budget_inr is None and actual.email_allowed is False
    assert req.budget_inr == 100000  # does not mutate the model response
    assert email_allowed("Compare shoes and email me") is True
