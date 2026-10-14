"""Explicit shopper constraints are authoritative, independent of model output."""

import math
import re
from decimal import Decimal

from app.schemas import Requirements

CURRENCY = r"(?:₹|\bINR\b|\bRs\.?|\brupees?\b)"
AMOUNT = r"(?P<number>-?\d[\d,]*(?:\.\d+)?)(?:\s*(?P<unit>thousand|lakhs?|lacs?|crores?|k)(?!\w))?"
BUDGET = r"\b(?:under|below|within|up\s+to|at\s+most|maximum|max|budget(?:\s+of)?|less\s+than|no\s+more\s+than)\b"
MONEY = re.compile(rf"{CURRENCY}\s*{AMOUNT}(?![\w,])|{AMOUNT.replace('number', 'suffix_number').replace('unit', 'suffix_unit')}\s*{CURRENCY}", re.I)
LIMIT = re.compile(rf"{BUDGET}\s*(?:is\s*)?[:=]?\s*(?:{CURRENCY}\s*)?{AMOUNT}(?![\w,])", re.I)
SCALE = {"": 1, "k": 1000, "thousand": 1000, "lakh": 100000, "lac": 100000, "crore": 10000000}
PHYSICAL_UNIT = re.compile(r"\s*(?:kg|g|grams?|km|cm|mm|inches?|inch|ft|gb|tb|mb|w|watts?|hz|mah|db|litres?|liters?|minutes?|hours?|days?|years?)\b", re.I)


def explicit_budget(goal: str) -> float | None:
    """Read numeric INR amounts and budget limits. Conflicting amounts need clarification.

    No stated amount means no budget; a model's plausible price is not a shopper's limit.
    Worded or conflicting budgets fail planning rather than silently relaxing a cap.
    """
    values = set()
    physical_limit = False
    for match in list(MONEY.finditer(goal)) + list(LIMIT.finditer(goal)):
        if match.re is LIMIT and PHYSICAL_UNIT.match(goal[match.end():]):
            physical_limit = True
            continue
        groups = match.groupdict()
        number = groups.get("number") or groups.get("suffix_number")
        unit = (groups.get("unit") or groups.get("suffix_unit") or "").lower().rstrip("s")
        amount = Decimal(number.replace(",", "")) * SCALE[unit]
        if amount <= 0:
            raise ValueError("The budget must be greater than zero")
        values.add(amount)
    if len(values) > 1:
        raise ValueError("Multiple monetary amounts were stated; specify one unambiguous INR budget")
    if values:
        amount = float(values.pop())
        if not math.isfinite(amount):
            raise ValueError("The budget is too large")
        return amount
    if not physical_limit and re.search(rf"{BUDGET}\s+(?:{CURRENCY}\s*)?(?:\d|one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred)\b", goal, re.I):
        raise ValueError("Could not read the budget; specify a numeric INR amount")
    return None


def email_allowed(goal: str) -> bool:
    text = goal.lower().replace("’", "'")
    return not re.search(
        r"\b(?:no|without)\s+(?:an?\s+)?e-?mail\b|"
        r"\b(?:do\s+not|don't|dont|never)\s+(?:send\s+(?:(?:me|an?|any|the)\s+){0,3})?e-?mail\b|"
        r"\b(?:do\s+not|don't|dont|never)\s+send\s+(?:it|this|the\s+(?:result|recommendation))\s+(?:by|via)\s+e-?mail\b",
        text,
    )


def constrain_requirements(goal: str, requirements: Requirements) -> Requirements:
    models = requested_models(goal, requirements.category)
    if not models:
        normalize = lambda text: re.sub(r"\W+", " ", text.casefold()).strip()
        models = [m for m in requirements.requested_models if normalize(m) and normalize(m) in normalize(goal)
                  and normalize(m) != normalize(requirements.category)]
    return requirements.model_copy(update={"budget_inr": explicit_budget(goal), "email_allowed": email_allowed(goal),
                                           "requested_models": models,
                                           "must_haves": list(dict.fromkeys(requirements.must_haves + models))})


def requested_models(goal: str, category: str) -> list[str]:
    """Preserve named products preceding the product category, including spaced model numbers.

    General requests without a model number stay general. The model remains visible even
    if the requirement LLM omitted it. No brand or product-category dictionary is needed.
    """
    words = re.findall(r"[a-z]+", category.lower())
    if not words:
        return []
    category_pattern = r"\s+".join(re.escape(w.rstrip("s")) + r"s?" for w in words)
    match = re.search(rf"\b{category_pattern}\b", goal, re.I)
    if not match:
        # The model may label 'headphones' as 'over-ear headphones'. Its last category
        # noun still anchors the original request without losing the named product.
        match = re.search(rf"\b{re.escape(words[-1].rstrip('s'))}s?\b", goal, re.I)
    if not match:
        return []
    head = goal[:match.start()].strip()
    head = re.sub(r"^.*?\b(?:compare|find|buy|recommend|looking\s+for|want|need)\b\s*(?:me\s+)?(?:a\s+|an\s+|new\s+)?", "", head, flags=re.I)
    # Preserve proper product names without numbers too (Apple AirPods Pro).
    named = bool(re.search(r"\d", head)) or len(re.findall(r"\b[A-Z][A-Za-z]+\b", head)) >= 2
    if not named or re.match(r"\d", head) or len(head.split()) > 10:
        return []
    models = [part.strip(" ,:;\"'") for part in re.split(r"\s+(?:vs\.?|versus|or|and)\s+", head, flags=re.I)]
    return [m for m in models if m]


def model_matches(name: str, model: str) -> bool:
    # WH-1000XM5 = WH1000XM5, Jolt 4 = JOLT4, 750 W = 750W.
    def tokens(text):
        return re.findall(r"[a-z]+|\d+", text.lower())
    wanted, actual = tokens(model), tokens(name)
    remaining = iter(actual)
    return all(any(word == token for word in remaining) for token in wanted)
