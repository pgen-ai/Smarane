"""Allowed types, JSON schema, validation and name normalization.

Single source of truth for the extraction contract. `extract.py` turns
ENTITY_TYPES / RELATIONSHIP_TYPES into a strict JSON schema so the model can only
emit legal values; `merge.py` reuses the normalization helpers to resolve the same
real-world thing across memories.
"""

from __future__ import annotations

import re
import unicodedata

# --- Allowed vocabulary (must stay in sync with system_prompt.txt) -----------

ENTITY_TYPES = [
    "PERSON", "DOCUMENT", "LOCATION", "ROOM", "BUILDING", "CITY", "COUNTRY",
    "STATE", "ORGANIZATION", "COMPANY", "BANK", "ACCOUNT", "DEVICE", "VEHICLE",
    "ITEM", "PRODUCT", "STORE", "WEBSITE", "SERVICE", "EVENT", "PAYMENT",
    "SUBSCRIPTION", "HEALTH_CONDITION", "MEDICATION", "DOCTOR", "PET", "DATE",
    "TIME", "EMAIL", "PHONE", "ADDRESS", "FINANCIAL_ACCOUNT", "INVESTMENT",
    "INSURANCE", "BILL", "UTILITY", "PASSWORD", "ACCOUNT_CREDENTIAL", "OTHER",
]

RELATIONSHIP_TYPES = [
    "OWNS", "HAS", "IS_LOCATED_IN", "INSIDE", "WORKS_AT", "LIVES_IN", "VISITED",
    "PURCHASED", "PURCHASED_FROM", "PURCHASED_ON", "USES", "HAS_SUBSCRIPTION",
    "HAS_ACCOUNT", "PAYS", "RECEIVED", "BELONGS_TO", "CONNECTED_TO",
    "RELATED_TO", "STORED_IN", "HAS_PHONE", "HAS_EMAIL", "HAS_ADDRESS",
    "INVESTED_IN", "HAS_POLICY", "SUFFERS_FROM", "TAKES_MEDICATION",
    "HAS_APPOINTMENT", "TRAVELLED_TO", "ATTENDED", "CREATED", "MODIFIED",
]

ENTITY_TYPE_SET = set(ENTITY_TYPES)
RELATIONSHIP_TYPE_SET = set(RELATIONSHIP_TYPES)

# When one canonical name is tagged with several types across memories, prefer
# the more specific one rather than letting a majority of vague labels win.
# Lower number == more specific.
TYPE_SPECIFICITY = {
    "PET": 0, "DOCTOR": 0, "PERSON": 1,
    "CITY": 0, "STATE": 1, "COUNTRY": 1, "ADDRESS": 1, "BUILDING": 1,
    "ROOM": 1, "STORE": 1, "LOCATION": 3,
    "BANK": 0, "COMPANY": 1, "ORGANIZATION": 2,
    "FINANCIAL_ACCOUNT": 0, "INVESTMENT": 0, "INSURANCE": 0, "ACCOUNT": 2,
    "BILL": 0, "UTILITY": 1, "PAYMENT": 1, "SUBSCRIPTION": 0,
    "DOCUMENT": 0, "DEVICE": 0, "VEHICLE": 0, "PRODUCT": 1, "ITEM": 3,
    "HEALTH_CONDITION": 0, "MEDICATION": 0,
    "EMAIL": 0, "PHONE": 0, "PASSWORD": 0, "ACCOUNT_CREDENTIAL": 0,
    "WEBSITE": 0, "SERVICE": 1, "EVENT": 1, "DATE": 0, "TIME": 0,
    "OTHER": 9,
}


# --- JSON schema for structured outputs -------------------------------------

def json_schema(strict: bool = True) -> dict:
    """JSON Schema for the Output Format in the system prompt.

    With `strict=True` this satisfies Azure OpenAI Structured Outputs, which
    enforces rules 8-13 (uppercase snake_case relationship names, types from the
    allowed list, valid JSON, every entity carrying an id) at decode time instead
    of leaving them to chance.

    Structured Outputs forbids free-form objects (`additionalProperties: true`),
    so in strict mode the `properties` bag is expressed as a list of
    `{key, value}` string pairs. `normalize_payload` folds it back into the
    `{"amount": "6300"}` shape the prompt's example shows, so nothing downstream
    of extraction has to know about this.
    """
    if strict:
        prop_bag = {
            "type": "array",
            "description": "Extra attributes as key/value pairs, e.g. "
                           "[{\"key\": \"amount\", \"value\": \"6300\"}]. Empty list if none.",
            "items": {
                "type": "object",
                "properties": {"key": {"type": "string"}, "value": {"type": "string"}},
                "required": ["key", "value"],
                "additionalProperties": False,
            },
        }
    else:
        prop_bag = {"type": "object", "additionalProperties": True}

    return {
        "type": "object",
        "properties": {
            "entities": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "name": {"type": "string"},
                        "type": {"type": "string", "enum": ENTITY_TYPES},
                        "aliases": {"type": "array", "items": {"type": "string"}},
                        "properties": prop_bag,
                        "confidence": {"type": "number"},
                    },
                    "required": ["id", "name", "type", "aliases", "properties", "confidence"],
                    "additionalProperties": False,
                },
            },
            "relationships": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "source": {"type": "string"},
                        "target": {"type": "string"},
                        "type": {"type": "string", "enum": RELATIONSHIP_TYPES},
                        "properties": prop_bag,
                        "evidence": {"type": "string"},
                        "confidence": {"type": "number"},
                    },
                    "required": ["source", "target", "type", "properties", "evidence", "confidence"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["entities", "relationships"],
        "additionalProperties": False,
    }


def normalize_payload(payload: dict) -> dict:
    """Fold strict-mode `[{key,value}]` property bags back into plain dicts.

    Idempotent, so it is safe to run over output from either response format.
    """
    for group in ("entities", "relationships"):
        for item in payload.get(group) or []:
            props = item.get("properties")
            if isinstance(props, list):
                item["properties"] = {
                    p["key"]: p["value"]
                    for p in props
                    if isinstance(p, dict) and p.get("key")
                }
            elif props is None:
                item["properties"] = {}
    return payload


# --- Validation --------------------------------------------------------------

class ValidationError(Exception):
    pass


def validate(payload: dict, memory_text: str, strict_evidence: bool = False) -> list[str]:
    """Check one extraction against the system prompt's rules.

    Returns a list of warnings. Raises ValidationError for structural problems
    that would make the record unusable downstream (bad types, dangling ids).
    """
    warnings: list[str] = []

    if not isinstance(payload, dict):
        raise ValidationError("payload is not an object")
    entities = payload.get("entities")
    rels = payload.get("relationships")
    if not isinstance(entities, list) or not isinstance(rels, list):
        raise ValidationError("'entities' and 'relationships' must both be arrays")

    seen_ids: set[str] = set()
    for ent in entities:
        for field in ("id", "name", "type"):
            if not ent.get(field):
                raise ValidationError(f"entity missing '{field}': {ent!r}")
        if ent["type"] not in ENTITY_TYPE_SET:
            raise ValidationError(f"entity type not in allowed list: {ent['type']!r}")
        if ent["id"] in seen_ids:  # rule 13
            raise ValidationError(f"duplicate entity id: {ent['id']!r}")
        seen_ids.add(ent["id"])
        conf = ent.get("confidence")
        if not isinstance(conf, (int, float)) or not 0.0 <= conf <= 1.0:
            raise ValidationError(f"entity confidence out of range: {conf!r}")

    for rel in rels:
        if rel.get("type") not in RELATIONSHIP_TYPE_SET:
            raise ValidationError(f"relationship type not in allowed list: {rel.get('type')!r}")
        for endpoint in ("source", "target"):
            if rel.get(endpoint) not in seen_ids:  # rule 12
                raise ValidationError(
                    f"relationship {endpoint} {rel.get(endpoint)!r} is not a declared entity id"
                )
        conf = rel.get("confidence")
        if not isinstance(conf, (int, float)) or not 0.0 <= conf <= 1.0:
            raise ValidationError(f"relationship confidence out of range: {conf!r}")
        # Rule 15: the evidence must be a real span of the memory. Extractions
        # routinely paraphrase, so this is a warning by default.
        evidence = (rel.get("evidence") or "").strip()
        if not evidence:
            warnings.append(f"relationship {rel['type']} has empty evidence")
        elif _squash(evidence) not in _squash(memory_text):
            msg = f"evidence not a verbatim span: {evidence!r}"
            if strict_evidence:
                raise ValidationError(msg)
            warnings.append(msg)

    orphans = seen_ids - {r["source"] for r in rels} - {r["target"] for r in rels}
    if orphans and rels:
        warnings.append(f"entities with no relationships: {sorted(orphans)}")

    return warnings


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


# --- Name normalization (rule 7, extended for cross-memory resolution) ------

# Leading determiners / possessives stripped before comparing names.
_LEADING = re.compile(
    r"^(?:my|our|his|her|their|its|the|teh|a|an|this|that|some)\s+",
    re.IGNORECASE,
)

# Corpus-specific aliases. Keys are already determiner-stripped and lowercased.
ALIASES: dict[str, str] = {
    "aadhaar": "Aadhaar Card",
    "aadhaar card": "Aadhaar Card",
    "aadhar": "Aadhaar Card",
    "aadhaar copy": "Aadhaar Card",
    "pan": "PAN Card",
    "pan card": "PAN Card",
    "passport": "Passport",
    "degree certificate": "Degree Certificate",
    "engineering degree certificate": "Degree Certificate",
    "bengaluru": "Bangalore",
    "blr": "Bangalore",
    "mysuru": "Mysore",
    "hdfc": "HDFC Bank",
    "hdfc bank": "HDFC Bank",
    "kotak": "Kotak Bank",
    "kotak account": "Kotak Bank",
    "amma": "Amma",
    "appa": "Appa",
    "steel almirah top drawer": "Steel Almirah Top Drawer",
    "almirah drawer": "Steel Almirah Drawer",
    "cloud": "Cloud Storage",
    "cloud storage": "Cloud Storage",
    "green folder": "Green File Folder",
    "green file folder": "Green File Folder",
    "fd": "Fixed Deposit",
    "fixed deposit": "Fixed Deposit",
    "sip": "SIP",
    "emi": "EMI",
    "rc": "RC",
    "gym membership": "Gym Membership",
    "credit card bill": "Credit Card Bill",
    "water bill": "Water Bill",
    "electricity bill": "Electricity Bill",
    "internet bill": "Internet Bill",
    "home loan": "Home Loan",
}

# Words that stay upper-case when title-casing a canonical name.
_ACRONYMS = {
    "pan", "rc", "sip", "fd", "emi", "upi", "ctc", "lpa", "hdfc", "vtu", "rto",
    "aws", "pg", "id", "bbmp", "psk", "inf", "ui", "ux", "kg", "km", "tv", "ac",
    "usb", "pdf", "iot", "hr", "it", "gst", "itr", "nps", "ppf", "elss", "sbi",
    "icici", "nri", "atm", "otp", "dob", "bp",
}


def canonical_name(name: str) -> str:
    """Collapse surface variants of the same entity to one canonical name.

    >>> canonical_name("my passport")
    'Passport'
    >>> canonical_name("The Passport")
    'Passport'
    >>> canonical_name("teh aadhaar card")
    'Aadhaar Card'
    """
    text = unicodedata.normalize("NFKC", name or "").strip()
    text = re.sub(r"\s+", " ", text)
    text = text.strip(" .,;:!?\"'")
    # Strip repeated leading determiners ("my the passport" -> "passport").
    while True:
        stripped = _LEADING.sub("", text, count=1)
        if stripped == text:
            break
        text = stripped
    key = text.casefold()
    if key in ALIASES:
        return ALIASES[key]
    return _titlecase(text)


def _titlecase(text: str) -> str:
    if not text:
        return text
    # Leave names that already carry deliberate capitalization (e.g. "iPhone",
    # "HDFC Bank", "Royal Enfield") alone.
    if any(c.isupper() for c in text[1:]):
        return text
    out = []
    for word in text.split(" "):
        bare = word.strip("().,")
        if bare.lower() in _ACRONYMS:
            out.append(word.replace(bare, bare.upper()))
        else:
            out.append(word[:1].upper() + word[1:] if word else word)
    return " ".join(out)


def entity_key(name: str, type_: str | None = None) -> str:
    """Merge key. Type is deliberately excluded: the same canonical name means
    the same thing, and `merge.py` reconciles disagreeing types via
    TYPE_SPECIFICITY."""
    return canonical_name(name).casefold()


def pick_type(type_votes: dict[str, int]) -> str:
    """Choose one type for an entity from all the types it was tagged with."""
    if not type_votes:
        return "OTHER"
    return max(
        type_votes.items(),
        key=lambda kv: (kv[1], -TYPE_SPECIFICITY.get(kv[0], 5)),
    )[0]
