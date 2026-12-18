"""Resolve only unambiguous, ledger-backed findings before semantic inference."""
import re
from .extraction import parse_spec, validate, _FIELD_KEYS


def extracted(requirements,text):
    if not isinstance(text,str) or not requirements or not requirements[0].startswith("extract "):
        return False
    fields={}
    for line in text.casefold().splitlines():
        key,sep,value=line.partition(":")
        if sep and value.strip() and value.strip() not in ("unknown","n/a","-","null"):
            fields.setdefault(key.strip(),[]).append(value.strip())
    def has(label):
        if len(fields.get(label,[]))==1:
            return True
        # A shortened entity label needs independent context identifying the entity.
        if label.endswith(" name") and label not in fields:
            entity=label[:-5]
            return (len(fields.get(entity,[]))==1 and
                    any(line.strip() in (entity+" details",entity+" information")
                        for line in text.casefold().splitlines()))
        return (label=="availability" and label not in fields and fields.get("status") in
                (["available"],["unavailable"],["in stock"],["out of stock"]))
    labels = [re.sub(r"^(?:extract )?(?:the )?", "", label.strip())
              for clause in requirements for label in re.split(r"\s*,\s*|\s+and\s+", clause)]
    return all(has(label) for label in labels)


def resolve(requirements,steps,evidence,local,structures=None):
    remaining=list(requirements)
    facts={e["id"]:e for e in evidence if e["outcome"]=="verified"}
    submissions={}
    for i in local:
        p=evidence[i-1]["proof"]
        source=facts.get(p.get("submission_id"))
        if p["scope"]!="submission" or not source or source["url"]!=p["url"]:
            continue
        submitted=source["result"].get("submission",{})
        if (submitted.get("verified") and dict(submitted["fields"])==p["submitted"]
                and all(p["submitted"].get(k)==v["value"] for k,v in p["expected_fields"].items())):
            submissions[source["id"]]=source["name"].casefold().split()
    for clause in requirements:
        m=re.fullmatch(r"both (?:([\w-]+) )?submissions",clause)
        if m and len(submissions)==2 and all(m[1] in (None,"form") or m[1] in words
                                             for words in submissions.values()):
            remaining.remove(clause)
    extracts=[(i,e) for i,e in enumerate(evidence,1) if e["action"]=="extract"]
    bound=[s for s in steps if s["action"]=="extract"]
    structures = structures or {}
    if len(extracts) == 1:
        i, fact = extracts[0]
        structure = structures.get(fact["id"], {})
        if structure.get("records") and structure.get("source", {}).get("url") == fact["url"]:
            requested = set(structure.get("requested_fields", []))
            for clause in list(remaining):
                spec = parse_spec(clause)
                fields = set(spec["fields"]) if spec else set()
                if fields and fields <= requested and fields <= set(_FIELD_KEYS) and not validate(
                        dict(spec, associated=True), structure, fact["result"]):
                    remaining.remove(clause)
                    local.append(i)
    if len(extracts)==len(bound)==1 and remaining:
        i,e=extracts[0]
        s=bound[0]
        if (e["id"] in facts and s.get("evidence_id")==e["id"] and s["url"]==e["url"]
                and s["instruction"].casefold()==remaining[0] and extracted(remaining,e["result"])):
            return [],local+[i]
    return remaining,list(dict.fromkeys(local))


def wire(data):
    """Keep ledger indices stable even when irrelevant rows are omitted."""
    if "unresolved" not in data or "evidence" not in data:
        return data
    requirements=data["unresolved"]
    # Preserve the complete extraction request for page/entity context and make
    # coordinated field requirements individually visible to the reviewer.
    requirements = list(dict.fromkeys(part for requirement in requirements
        for part in ([requirement, *re.split(r"\s*,\s*|\s+and\s+", requirement)[1:]]
                     if requirement.startswith("extract ") else [requirement])))
    rows=data["evidence"]
    extraction=any(r.startswith("extract ") for r in requirements)
    if extraction and any(e["action"]=="extract" for e in rows) and not any(
            re.search(r"\b(?:submissions?|form|verify|click|search|open|navigate|visit|follow|screenshot|scroll|switch)\b",r) for r in requirements):
        rows=[e for e in rows if e["action"]=="extract" or e.get("proof",{}).get("semantic_binding")]
    else:
        rows=[e for e in rows if e["action"]!="wait"]
    # Without an extraction, a page transition may be the only source of text.
    observations={a["id"]:a["after"].get("text") for a in data.get("actions",[])
                  if a.get("after") and a.get("id")} if not any(e["action"]=="extract" for e in rows) else {}
    compact=[]
    for e in rows:
        row={k:e[k] for k in ("index","url","action","name","result") if e.get(k)}
        if observations.get(e.get("id")):
            row["observed"]=observations[e["id"]]
        if e.get("proof"):
            row["proof"]={k:v for k,v in e["proof"].items() if k in ("submitted","excerpt","scope","instruction","destination","semantic_binding")}
        compact.append(row)
    params={k:v for k,v in data.get("task",{}).items() if k.lower() not in {
        "task","tasks","instruction","instructions","goal","objectives","objective","prompt",
        "url","model","max_steps","timeout","expected","sites","headless"}}
    indices = {row["index"] for row in compact}
    objectives = [goal for goal in data.get("objectives", []) if goal.get("citation") in indices]
    return dict(unresolved=requirements,evidence=compact,**({"objectives":objectives} if objectives else {}),
                **({"parameters":params} if params else {}),
                **({"correction":data["correction"]} if "correction" in data else {}))


def inconsistency(audit,allowed):
    text=audit.summary.lower()
    refs={int(i) for i in re.findall(r"(?:(?:citation|evidence)(?: index)?\s*#?\s*|\[)(\d+)",text)}
    for group in re.findall(r"\[([0-9, ]+)\]",text):
        refs.update(map(int,re.findall(r"\d+",group)))
    cited=set(audit.citations)
    if not cited<=allowed or not refs<=cited:
        return "Cite only supplied indices and include every referenced index."
    if audit.satisfied:
        if not cited or not text.strip() or re.search(
                r"\b(?:not (?:fully )?(?:satisfied|verified|supported|met)|insufficient evidence|"
                r"missing evidence|cannot (?:confirm|verify)|unmet requirements?|unsatisfied|not enough evidence|unverified|still missing)\b",text):
            return "Positive verdict requires cited evidence and no unresolved gaps."
    elif re.search(r"\ball (?:unresolved |requested )?(?:semantic )?(?:findings|requirements|objectives|checks) (?:are |were |have been )?(?:satisfied|met|verified|complete)\b",text):
        return "Verdict conflicts with summary. Reassess only the cited findings."
