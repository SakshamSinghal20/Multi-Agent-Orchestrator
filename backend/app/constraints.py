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
    return requirements.model_copy(update={"budget_inr": explicit_budget(goal), "email_allowed": email_allowed(goal)})
