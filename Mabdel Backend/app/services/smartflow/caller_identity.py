"""Match a caller's phone across canonical and older formatted CRM records."""
from __future__ import annotations

import re


def phone_identity_filter(phone: str | None, *fields: str) -> dict:
    digits = re.sub(r"\D", "", str(phone or ""))
    if not 7 <= len(digits) <= 15:
        return {"$or": [{"_id": {"$in": []}}]}
    variants = {digits}
    if len(digits) == 11 and digits.startswith("1"):
        variants.add(digits[1:])
    elif len(digits) == 10:
        variants.add("1" + digits)
    patterns = [r"\D*".join(re.escape(char) for char in value) for value in sorted(variants)]
    pattern = r"^\D*(?:" + "|".join(patterns) + r")\D*$"
    return {"$or": [{field: {"$regex": pattern}} for field in fields or ("phone",)]}
