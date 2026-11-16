"""Conservative reuse of persisted, claim-bound research on a confirmed revision."""
import re
from datetime import datetime, timedelta, timezone
from app.evidence import Evidence, normalize, valid_evidence


def brand_matches(name: str, brands: list[str]) -> bool:
    return any(re.search(rf'(?<!\w){re.escape(brand.strip())}(?!\w)', name, re.I)
               for brand in brands if brand.strip())


def fresh_evidence(record, identity: str, claim: str, days: int, now: datetime):
    if not valid_evidence(record, identity, claim):
        return None
    evidence = Evidence.model_validate(record)
    if not timedelta() <= now - evidence.retrieved_at <= timedelta(days=days):
        return None
    return evidence.model_dump(mode='json')


def saved_products(inputs: dict, tool: str, identity: str) -> list[dict]:
    return [p for p in inputs.get('_reuse', {}).get(tool, {}).get('products', [])
            if p.get('product_id') == identity]


def reusable_specs(inputs: dict, identity: str, wanted: list[str], now=None) -> dict[str, dict]:
    now = now or datetime.now(timezone.utc)
    products = saved_products(inputs, 'agent.specs', identity)
    reusable = {}
    for name in wanted:
        matching = [s for p in products for s in p.get('specs', [])
                    if normalize(s.get('criterion', '')) == normalize(name)]
        if not matching or any(s.get('status') != 'supported' or
                normalize(s.get('value', '')) in {'', 'unknown'} for s in matching):
            continue
        if len({normalize(s['value']) for s in matching}) != 1:
            continue
        records = [fresh_evidence(e, identity, s['value'], 7, now)
                   for s in matching for e in s.get('evidence', [])]
        records = [e for e in records if e]
        if records:
            s = matching[0]
            reusable[name] = {**s, 'criterion': name, 'evidence': records,
                              'source_url': records[0]['source_url'],
                              'evidence_quote': records[0]['evidence_quote']}
    return reusable


def reusable_reviews(inputs: dict, identity: str, now=None) -> dict[str, list]:
    now = now or datetime.now(timezone.utc)
    result = {'pros': [], 'cons': []}
    for product in saved_products(inputs, 'agent.review', identity):
        for kind in result:
            for point in product.get(kind, []):
                if re.search(r'\u20b9|\b(?:inr|rupees?|rs\.?|price|costs?|ratings?|rated)\b', point.get('point', ''), re.I):
                    continue
                record = fresh_evidence(point.get('evidence'), identity, point.get('point', ''), 1, now)
                if record:
                    result[kind].append({**point, 'evidence': record,
                        'source_url': record['source_url'], 'evidence_quote': record['evidence_quote']})
    return result
