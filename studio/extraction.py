"""Parse requested extraction scope and validate structured extraction evidence."""
import re


_COUNT_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}

_FIELD_ALIASES = (
    (r"\b(?:product\s+|book\s+|article\s+|item\s+)?(?:names?|titles?|headings?)\b", "name"),
    (r"\bauthors?|bylines?|writers?\b", "author"),
    (r"\bprices?|costs?|amounts?\b", "price"),
    (r"\bavailability|stock(?:\s+status)?\b", "availability"),
    (r"\bstatus\b", "availability"),
    (r"\btags?|categories|category\b", "tags"),
    (r"\bquotes?|excerpts?\b", "quote"),
    (r"\bdescriptions?|summaries|summary\b", "description"),
    (r"\blabels?\b", "label"),
    (r"\b(?:destination\s+|resolved\s+)?urls?|hrefs?|link\s+address(?:es)?\b", "url"),
    (r"\blinks?|anchors?\b", "link"),
    (r"\btext|contents?\b", "text"),
)


def _canonical(text):
    value = " ".join(text.casefold().split())
    for pattern, key in _FIELD_ALIASES:
        if re.search(pattern, value):
            return key
    value = re.sub(r"^(?:their|its|the|all|each|displayed|visible)\s+", "", value)
    value = re.sub(r"[^a-z0-9]+", "_", value).strip("_")
    return value or "value"


def _fields(phrase, fmt):
    phrase = re.sub(r"\s+", " ", phrase).strip(" .,")
    if fmt == "links":
        fields = []
        if re.search(r"\b(?:labels?|names?|text)\b", phrase, re.I):
            fields.append("label")
        if re.search(r"\b(?:urls?|hrefs?|destinations?|addresses?)\b", phrase, re.I):
            fields.append("url")
        return fields or ["link"]
    fields = []
    for item in re.split(r"\s*,\s*|\s+and\s+", phrase):
        item = re.sub(r"^(?:their|its|the|all|each|displayed|visible|with)\s+", "",
                      item.strip(), flags=re.I)
        item = re.sub(r"\s+(?:for each|per)\b.*$", "", item, flags=re.I).strip()
        if not item:
            continue
        key = _canonical(item)
        if key not in fields:
            fields.append(key)
    return fields


def parse_spec(text):
    """Return an extraction request specification, or None if not extraction."""
    raw = re.sub(r"^(?:please\s+|then\s+)", "", text.strip(), flags=re.I)
    entity = ""
    associated = False
    for_each = re.match(r"^for\s+(?:each|every)\s+(.+?)\s*,?\s*"
                        r"(?:extract|identify|collect|list|gather|retrieve|record|note)\s+(.+)$",
                        raw, re.I)
    if for_each:
        entity = for_each[1].strip(" .")
        associated = True
        raw = "extract " + for_each[2].strip()
    match = re.match(r"^(?:extract|identify|collect|list|gather|retrieve|record|note)\s+(.+)$",
                     raw, re.I)
    if not match:
        return None
    body = match[1].strip()
    if re.search(r"\b(?:links?|urls?)\b", body, re.I) and not re.search(
            r"\b(?:tables?|page text|body text)\b", body, re.I):
        fmt = "links"
    elif re.search(r"\btables?\b", body, re.I):
        fmt = "tables"
    else:
        fmt = "text"
    count = None
    requested_count = False
    counted = re.search(r"\b(?:first|top|last|next|initial)\s+"
                        r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b",
                        body, re.I)
    if not counted:
        counted = re.search(r"\b(?:extract|identify|collect|list|gather|retrieve|record|note)\s+"
                            r"(?:the\s+)?(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
                            r"(?:displayed|visible|shown|available|recent|newest|matching)?\s*\w+",
                            raw, re.I)
    if counted:
        token = counted[1].casefold()
        count = int(token) if token.isdigit() else _COUNT_WORDS[token]
        requested_count = True
        body = re.sub(r"^(?:the\s+)?(?:first|top|last|next|initial)\s+"
                      r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s*"
                      r"(?:displayed|visible|shown|available|matching|recent)?\s*",
                      "", body, count=1, flags=re.I)
    elif re.search(r"\ball\b", body, re.I):
        requested_count = True
        body = re.sub(r"^all\s+(?:the\s+)?(?:visible|displayed|shown|available)?\s*", "",
                      body, flags=re.I)
    body = re.sub(r"^(?:the\s+)?(?:displayed|visible|shown|available)\s+", "", body,
                  flags=re.I)
    body = re.sub(r"^(?:the\s+)(?=[a-z])", "", body, count=1, flags=re.I)
    # Remove association tails before splitting fields.
    association = re.search(r"\bfor\s+(?:each|every)\s+(.+)$", body, re.I)
    if association:
        entity = association[1].strip(" .")
        associated = True
        body = body[:association.start()].strip()
    if re.search(r"\btheir\s+|\bits\s+", body, re.I):
        associated = True
    fields = _fields(body, fmt)
    # Phrases like "q", "its tags" name a relation to the previous record.
    if fmt == "text" and re.search(r"\b(?:quotes?|records?|items?|products?|entries)\b", body, re.I):
        if not any(field == "quote" for field in fields) and re.search(r"\bquotes?\b", body, re.I):
            fields.insert(0, "quote")
    return dict(format=fmt, fields=fields, count=count, requested_count=requested_count,
                entity=entity, associated=associated, raw=text.strip())


def structured(text):
    """Whether a clause is specific enough for deterministic extraction."""
    spec = parse_spec(text)
    if not spec:
        return None
    simple = re.fullmatch(
        r"(?:extract|identify|collect|list|read|gather|retrieve|record|note)\s+"
        r"(?:the\s+)?(?:(?:page|visible|displayed)\s+)?(?:text|links|tables)",
        text.strip(), re.I)
    if simple:
        return None
    if spec["format"] == "text" and any(field not in _FIELD_KEYS for field in spec["fields"]):
        return None
    if (spec["count"] is not None or spec["requested_count"]
            or spec["format"] in ("links", "tables")
            or spec["associated"] and spec["entity"]):
        return spec
    return None


_FIELD_KEYS = {
    "name": ("name", "title"),
    "price": ("price", "cost"),
    "availability": ("availability", "status", "stock"),
    "author": ("author", "byline"),
    "tags": ("tags", "categories", "tag"),
    "quote": ("quote", "text", "name"),
    "description": ("description", "text", "summary"),
    "link": ("url", "href", "link"),
    "label": ("label", "name", "title"),
    "url": ("url", "href"),
    "text": ("text", "description", "quote"),
}


def _present(record, field):
    keys = _FIELD_KEYS.get(field, (field,))
    custom = record.get("fields") if isinstance(record.get("fields"), dict) else {}
    for key in keys:
        value = record.get(key)
        if isinstance(value, (list, tuple)):
            if any(str(item).strip() for item in value):
                return True
        elif value is not None and str(value).strip():
            return True
    normalized = re.sub(r"[^a-z0-9]+", " ", field).strip()
    for key, value in custom.items():
        if re.search(re.escape(normalized), re.sub(r"[^a-z0-9]+", " ", str(key).casefold())) \
                and str(value).strip():
            return True
    return False


def validate(spec, structure, result):
    """Return a bounded missing-field list; empty means requested evidence exists."""
    if not spec or not isinstance(structure, dict):
        return []
    expected = spec.get("fields", [])
    count = spec.get("count")
    if spec.get("format") == "links":
        rows = structure.get("links") or []
        if expected and not rows:
            return ["link"]
        missing = []
        if count is not None and len(rows) < count:
            missing.append(f"{count} links (found {len(rows)})")
        if isinstance(result, list) and result:
            if "label" in expected and not all(
                    isinstance(row, (list, tuple)) and len(row) == 2 and str(row[0]).strip()
                    for row in result):
                missing.append("label")
            if "url" in expected and not all(
                    isinstance(row, (list, tuple)) and len(row) == 2 and str(row[1]).startswith(("http://", "https://"))
                    for row in result):
                missing.append("url")
        return missing
    records = structure.get("records") or []
    missing = []
    if count is not None and len(records) < count:
        missing.append(f"{count} records (found {len(records)})")
    if not records:
        return missing
    # Preserve generic prose evidence for semantic review. For explicitly counted
    # or associated records, require every returned record to contain each known field.
    criterion = all if count is not None or spec.get("associated") else any
    missing.extend(field for field in expected if field in _FIELD_KEYS
                   and not criterion(_present(record, field) for record in records))
    return missing


def apply_spec(spec, structure):
    """Clamp structured records to the requested count and annotate provenance."""
    if not isinstance(structure, dict):
        return structure
    structure["requested_fields"] = list(spec.get("fields") or []) if spec else []
    requested = spec.get("count") if spec else None
    records = structure.get("records") or []
    if requested is not None and len(records) > requested:
        structure["records"] = records[:requested]
        structure["truncated"] = True
    structure["requested_count"] = requested
    structure["returned_count"] = len(structure.get("records") or [])
    links = structure.get("links")
    if requested is not None and isinstance(links, list) and len(links) > requested:
        structure["links"] = links[:requested]
        structure["truncated"] = True
        structure["returned_count"] = len(structure["links"])
    return structure
