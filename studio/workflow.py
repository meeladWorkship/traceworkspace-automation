"""Preserve clause order while expanding shorthand into existing executor methods."""
import re
from .methods import label


def content_assertion(raw):
    return bool(re.fullmatch(r"(?:verify|assert|confirm) (?:that )?(?:it|the content) (?:appears|loads|is visible)",raw,re.I))


_VISUAL_PAIR = r"(?:(?:the |both )?(?:two |these |both of the )?(?:screen ?shots|captures|images))"
_COMPARE = re.compile(
    r"(?:compare (?:visually )?"+_VISUAL_PAIR+r"(?: visually)?"
    r"(?: (?:for|to (?:find|check for|identify)) (?:any )?(?:visual )?(?:differences?|changes?))?"
    r"|compare (?:the )?(?:two )?(?:screen ?shots|captures|images) (?:for|to (?:find|check for|identify)) "
    r"(?:any )?(?:visual )?(?:differences?|changes?))", re.I)
_VISUAL_ASSERTION = (
    r"(?:verify|assert|confirm|check) (?:that )?{subject} "
    r"(?P<outcome>match|differ|do not match|are identical|are the same|are unchanged|are different|"
    r"show no (?:visual )?differences?|show (?:a )?(?:visual )?differences?|"
    r"(?:have|contain|show) (?:no )?(?:any )?(?:visual )?(?:differences?|changes?))"
)
_SCREENSHOT = re.compile(
    r"(?:(?:capture|take|save|create) )?(?:an? |the |another )?"
    r"(?:initial |first |second |third |next |final |last |new |another )?screen ?shot"
    r"(?: of (?:the |this |current )?(?:(?:current|final|visible) )?(?:webpage|web page|page|screen|viewport))?"
    r"(?: without (?:changing (?:the |this )?(?:page|screen|viewport)|making (?:any )?changes(?: to the page)?))?",
    re.I,
)


def visual_expectation(raw):
    if _COMPARE.fullmatch(raw):
        return "any"
    # A pronoun is bound only when the preceding phrase identifies its image pair.
    conjunction=re.search(r" and ",raw,re.I)
    joined=conjunction and _COMPARE.fullmatch(raw[:conjunction.start()])
    subject=r"(?:"+_VISUAL_PAIR+r"|they)" if joined else _VISUAL_PAIR
    assertion=raw[conjunction.end():] if joined else raw
    match=re.fullmatch(_VISUAL_ASSERTION.format(subject=subject),assertion,re.I)
    if match:
        phrase=match["outcome"].casefold()
        return "match" if (phrase in ("match","are identical","are the same","are unchanged")
                           or re.search(r"\bno\b",phrase)) else "changed"


def expand(raw, previous, last_value):
    if expectation:=visual_expectation(raw):
        return [("compare",expectation,"")]
    if _SCREENSHOT.fullmatch(raw):
        return [("screenshot","","")]
    m=re.fullmatch(r"search for (.+?) (?:using|with|by pressing) (?:the )?(enter|return)(?: key)?",raw,re.I)
    if m:
        return [("fill",m[1].strip("'\""),"search"),("key","Enter","search")]
    m=re.fullmatch(r"search for (.+)",raw,re.I)
    if m:
        return [("fill",m[1].strip("'\"“”"),"search"),("key","Enter","search")]
    if previous in ("click","double","key") and content_assertion(raw):
        return [("wait","condition:content","")]
    m=re.fullmatch(r"(?:replace|change|update|set) (?:the )?(.+?) (?:with|to) (.+)",raw,re.I)
    if m:
        field=re.sub(r" (?:query|text)$","",label(m[1]))
        return [("change",m[2].strip("'\""),field)]
    m=re.fullmatch(r"switch (?:the )?(.+?) to (.+)",raw,re.I)
    if m:
        return [("change",m[2],re.sub(r" type$","",label(m[1])))]
    if previous=="wait" and last_value and re.fullmatch(r"(?:verify|assert|confirm) (?:the )?(?:displayed |visible )?text",raw,re.I):
        return [("verify",last_value,"")]
    if last_value and re.fullmatch(r"(?:verify|assert|confirm) (?:the )?(?:updated |new |displayed |visible )?(?:search )?results?",raw,re.I):
        return [("verify",last_value,"")]
    m=re.fullmatch(r"submit (?:using|with|by clicking) (?:the )?(.+?) button",raw,re.I)
    if m:
        return [("click","",label(m[1]))]
    m=re.fullmatch(r"submit (?:the )?(?:current |this |practice |registration |web )*form(?:\s+now)?",raw,re.I)
    if m:
        return [("click","","submit")]
    m=re.fullmatch(r"(save|load|submit) (.+?)(?: again)?",raw,re.I)
    if m and not re.search(r"screen ?shot|report|\busing\b",raw,re.I):
        name=label(m[1]+" "+m[2])
        if m[1].lower()=="submit" and name.endswith(" form"):
            name="submit"
        return [("click","",name)]
    if re.fullmatch(r"wait (?:until|for) (?:it|the content) (?:appears|loads|to appear|to load)",raw,re.I):
        return [("wait","condition:content","")]
    if re.fullmatch(r"(?:switch|go|return) (?:back )?to (?:that|this) tab",raw,re.I):
        return [("tab","new","")]
    m=re.fullmatch(r"(?:switch|go|return) (?:back )?to (?:the )?(.+?) tab",raw,re.I)
    if m:
        target=m[1].strip().lower()
        target={"newly opened":"new","newly-opened":"new","new":"new","last":"last",
                "that":"new","this":"new","active":"current","current":"current",
                "original":"original","first":"original","previous":"previous"}.get(target,target)
        return [("tab",target,"")]
    m=re.fullmatch(r"close (?:the )?(.+?) tab",raw,re.I)
    if m and m[1].lower() not in ("current","active","new"):
        return [("close","",label(m[1]))]
    if re.fullmatch(r"(?:reload|refresh)(?: (?:the )?(?:(?:current|this|details?|product|selected|[\w-]+) )?(?:page|webpage|site))?",raw,re.I):
        return [("reload","","")]
    if re.fullmatch(r"(?:go|navigate|move) (?:back|to (?:the )?previous page)(?: (?:in|using) (?:the )?browser history| in history)?",raw,re.I) or \
            re.fullmatch(r"return to (?:the )?previous page",raw,re.I):
        return [("back","","")]
    if re.fullmatch(r"(?:go|navigate|move) forward(?: (?:in|using) (?:the )?browser history| in history)?",raw,re.I):
        return [("forward","","")]
    m=re.fullmatch(r"to (?:the )?(top|bottom)",raw,re.I)
    if m and previous=="scroll":
        return [("scroll",m[1].lower(),"")]
    return []


def validate(steps, clauses, instructions, strict=True):
    """Fail closed on missing ordered operations rather than skipping to a later form."""
    errors=[]
    for i,s in enumerate(steps,1):
        if s["id"]!=i or s["depends_on"]!=([i-1] if i>1 else []):
            errors.append(f"Invalid dependency at objective {i}")
        if s["action"]=="compare" and sum(p["action"]=="screenshot" for p in steps[:i-1])<2:
            errors.append("Screenshot comparison requires two earlier screenshot objectives")
        if s.get("scope")=="submission" and not any(
                p["action"] in ("key","click","double") for p in steps[:i-1]):
            errors.append("No preceding submission for "+s["instruction"])
    for clause,assigned in clauses:
        if strict and not assigned and not re.fullmatch(r"open (?:the )?(?:web)?page",clause,re.I) and re.match(r"^(?:press|fill|replace|switch|change|select|enter|submit|click|type|uncheck|tick|search for|close|navigate|open|visit|wait|scroll)\b",clause,re.I):
            errors.append("No execution binding for "+clause)
        negative=re.match(r"^(?:never|do not|don't) (.+)$",clause,re.I)
        if negative and any(negative[1].casefold()==text.casefold() for text in instructions.values()):
            errors.append("Contradictory instruction: "+clause)
    return errors


_COORDINATED=re.compile(r"^(?:please |then |and |\d+[.)] *)*(?:select|choose|check|uncheck|tick|untick|verify|assert|confirm|report|extract)\b",re.I)
_ACTION_START=re.compile(
    r"^(?:then\b|please\b|click|double[- ]click|fill|type|enter|input|select|choose|check|uncheck|tick|untick|"
    r"submit|press|hit|search|replace|change|update|set|verify|assert|confirm|scroll|extract|identify|"
    r"collect|list|read|find|gather|retrieve|record|note|describe|compare|report|summari[sz]e|generate|"
    r"provide|give|present|write|produce|prepare|create|explain|analy[sz]e|open|visit|navigate|go|return|"
    r"follow|browse|switch|close|wait|reload|refresh|capture|take|save|locate|inspect|never|avoid|"
    r"for|do not|don't|ignore|skip|interact|restrict)\b",re.I)


def _coordinated(prefix, suffix):
    """Keep coordinated option lists and verification objects together on and/comma."""
    left=re.sub(r"^(?:please |then |and |\d+[.)] *)+","",prefix.strip(),flags=re.I)
    right=suffix.lstrip()
    if not left or not right or not _COORDINATED.match(left):
        return False
    # "Extract text and links" names two formats, not one compound field list.
    if re.match(r"^extract\b",left,re.I) and re.fullmatch(r"(text|links|tables)\b.*",right,re.I):
        return False
    return not _ACTION_START.match(right)


def clauses(text, *, with_separator=False):
    """Split instructions only outside quoted literals, including multiline field values."""
    start=0
    separator=""
    for match in re.finditer(r'''"(?:\\.|[^"\\])*"|“[^”]*”|(?<!\w)'[^']*'(?!\w)|[,;\n]|\.(?=\s|$)|\s+(?:and then|and|then|but)\s+''',text,re.I):
        if match[0][0] in ('"', "'", "“"):
            continue
        token=match[0]
        if token.strip()=="," and re.match(r"^(?:for|on|within|across)\s+(?:each|every|all)\b",
                re.sub(r"^(?:please |then |and |\d+[.)] *)+","",text[start:match.start()].strip(),flags=re.I),re.I):
            continue
        if token.strip().lower() in ("and", ",") and _coordinated(text[start:match.start()],text[match.end():]):
            continue
        part=text[start:match.start()]
        yield (part,separator) if with_separator else part
        start=match.end()
        separator=match[0].lower() if match[0]=="\n" else match[0].strip().lower()
    yield (text[start:],separator) if with_separator else text[start:]


# Conditions are limited to facts exposed by the browser observation. Keep
# condition/action pairs together before ordinary clause binding.
_GUARD = re.compile(r"\b(if|unless|when|otherwise)\b", re.I)
_OPTIONAL = re.compile(r"\boptional(?:ly)?\b", re.I)
_QUOTED = re.compile(r'''"(?:\\.|[^"\\])*"|“[^”]*”|(?<!\w)'[^']*'(?!\w)''')
_PREDICATE = re.compile(
    r"(.+?)\s+(?:(?:is|are)\s+)?(not\s+)?"
    r"(present|visible|shown|enabled|exists|appears|absent|hidden|disabled)", re.I)
_ACTION = re.compile(r"\b(?:select|choose|click|double[- ]click|take|capture|save|verify|assert|confirm|scroll|extract|fill|type)\b", re.I)


class ConditionChanged(ValueError):
    """The browser observation no longer supports dispatching a guarded action."""


def unquoted(text):
    return _QUOTED.sub(lambda match: "\x01" * len(match[0]), text)


def predicate(text):
    option=re.fullmatch(r"(.+?) (?:is )?(not )?available in (?:the )?(.+?) (?:dropdown|drop-down|select(?: menu)?)",text,re.I)
    if option:
        return label(option[3]), "dropdown", option[1].strip(" '\"“”"), bool(option[2])
    match = _PREDICATE.fullmatch(text.strip())
    if not match:
        return None
    subject, negate, state = match.groups()
    subject = re.sub(r"^(?:(?:the|an?|optional)\s+)+", "", subject, flags=re.I)
    role = re.search(r"\s+(button|link|field|heading|text)$", subject, re.I)
    name = subject[:role.start()] if role else subject
    return name.strip(" '\"“”").casefold(), role[1].lower() if role else "", state.lower(), bool(negate)


def split_fallback(part, separator):
    marker=re.search(r"\s+(?:else|otherwise)\s+",unquoted(part),re.I)
    if marker:
        return (part[:marker.start()], separator), ("otherwise "+part[marker.end():], "")
    return ((part, separator),)


def instruction_clauses(text):
    """Keep an adjacent comparison and assertion bound to one measurement."""
    previous=None
    for clause in _instruction_clauses(text):
        if previous:
            raw, optional, gate, error=previous
            combined=f"{raw} and {clause[0]}"
            if (not error and not clause[3] and previous[1:3]==clause[1:3]
                    and _COMPARE.fullmatch(raw) and visual_expectation(combined) in ("match","changed")):
                previous=(combined,optional,gate,None)
                continue
            yield previous
        previous=clause
    if previous:
        yield previous


def _instruction_clauses(text):
    """Yield an action, optional flag and branch metadata without splitting literals."""
    parts=(piece for part,separator in clauses(text,with_separator=True)
           for piece in split_fallback(part,separator))
    branch = previous_gate = None
    negated = False
    for part,separator in parts:
        raw = re.sub(r"^(?:please |then |and |\d+[.)] *)+", "", part.strip(), flags=re.I)
        if not raw:
            continue
        explicit_negative = bool(re.match(r"^(?:do not|don't|never|avoid|refrain from|must not)\b",raw,re.I))
        negated = explicit_negative or (negated and separator in (",","and")
                                        and not re.match(r"^(?:then|instead|but)\b",part.strip(),re.I))
        if negated:
            branch = previous_gate = None
            yield raw if re.match(r"^(?:do not|don't|never|avoid)\b",raw,re.I) else "Do not "+raw, False, None, None
            continue
        raw=re.sub(r"^else\b","otherwise",raw,flags=re.I)
        trailing=re.search(r"\s+otherwise$",unquoted(raw),re.I)
        if trailing and not re.match(r"^otherwise\b",raw,re.I):
            raw="otherwise "+raw[:trailing.start()]
        grammar = unquoted(raw)
        optional = False
        marker = _GUARD.search(grammar)
        gate = None
        if marker and marker[1].lower() == "otherwise":
            if marker.start() != 0 or branch is None:
                yield raw, optional, None, "Fallback has no supported preceding condition"
                continue
            gate = (branch[0], branch[1], not branch[2])
            raw = raw[marker.end():].strip()
            if re.fullmatch(r"skip (?:it|this|that)(?: (?:action|step))?",raw,re.I):
                previous_gate=None
                continue
        elif marker:
            keyword = marker[1].lower()
            if marker.start() == 0:
                remainder = raw[marker.end():].strip()
                split = next((m for m in _ACTION.finditer(unquoted(remainder))
                              if predicate(remainder[:m.start()].rstrip(" :"))), None)
                if split:
                    condition, raw = remainder[:split.start()].rstrip(" :"), remainder[split.start():]
                else:
                    action,_=next(parts, ("",""))
                    condition, raw = remainder, action.strip()
            else:
                condition=raw[marker.end():]
                raw=re.sub(r"\bonly\s*$","",raw[:marker.start()],flags=re.I).strip()
            test = predicate(condition)
            short=re.sub(r"^it (?:is )?","",condition.strip().lower())
            if short in ("present", "visible", "enabled", "available", "found"):
                status = "present" if short in ("available", "found") else short
                target = re.fullmatch(r"(?:optionally\s+)?(?:double[- ]click|click)(?: on)? (.+)", raw, re.I)
                if target and target[1].strip().lower() not in ("it", "that", "this"):
                    test = predicate(target[1] + " is " + status)
                elif not test and keyword in ("if","when"):
                    # A trailing condition like "Enter X as subject if available"
                    # is an optional control/option existence gate, not an error.
                    field=None
                    field_match=re.search(r"\s+(?:as|into|in)\s+(?:the\s+)?(.+?)$",raw,re.I)
                    from_match=re.search(r"\s+(?:from|in)\s+(?:the\s+)?(.+?)(?:\s+(?:dropdown|drop-down|select(?: menu)?))?$",raw,re.I)
                    if re.match(r"^(?:select|choose)\b",raw,re.I) and from_match:
                        value=re.match(r"^(?:select|choose)\s+(.+?)\s+(?:from|in)\s+",raw,re.I)
                        if value:
                            test=predicate(value[1].strip(" '\"“”")+" is available in the "+from_match[1].strip(" '\"“”")+" dropdown")
                    if not test:
                        if field_match:
                            field=field_match[1].strip(" '\"“”")
                            if re.match(r"^(?:select|choose)\b",raw,re.I) and " as " not in raw.casefold():
                                value=re.match(r"^(?:select|choose)\s+(.+?)\s+(?:as|into|in)\s+",raw,re.I)
                                if value:
                                    test=predicate(value[1].strip(" '\"“”")+" is available in the "+field+" dropdown")
                            if not test:
                                field=re.sub(r"\s+(?:field|input|box|textbox|dropdown|drop-down)$","",field,flags=re.I)
                                test=predicate("the "+field+" field is present")
                        else:
                            into=re.search(r"\s+(?:in|into)\s+(?:the\s+)?(.+?)(?:\s+(?:field|input|box|textbox))?$",raw,re.I)
                            if into:
                                field=re.sub(r"\s+(?:field|input|box|textbox)$","",into[1].strip(" '\"“”"),flags=re.I)
                                test=predicate("the "+field+" field is present")
            if keyword=="if" and short=="possible" and raw and not _GUARD.search(unquoted(raw)):
                optional=True
                branch=None
            elif not test or not test[0] or not raw or _GUARD.search(unquoted(raw)):
                branch = previous_gate = None
                yield raw, bool(_OPTIONAL.search(unquoted(raw))), None, "Unsupported conditional instruction"
                continue
            else:
                # An otherwise branch shares an identity with its preceding test.
                branch = (object(), test, keyword == "unless")
                gate = branch
                name, role, _, _ = test
                raw = re.sub(r"^(click|double[- ]click)(?: on)? (?:it|that|this)(?: button| link)?$",
                             lambda match: f"{match[1]} {name}" + (f" {role}" if role else ""), raw, flags=re.I)
        elif separator in (",","and","then") and previous_gate:
            gate=previous_gate
        else:
            branch = None
        previous_gate=gate
        markers=list(_OPTIONAL.finditer(unquoted(raw)))
        for match in reversed(markers):
            raw = raw[:match.start()].rstrip()+" "+raw[match.end():].lstrip()
        if gate and gate[1][1]=="dropdown":
            selection=re.fullmatch(r"(?:select|choose) (.+)",raw.strip(),re.I)
            if selection and not re.search(r"\s+(?:from|in)\s+",unquoted(selection[1]),re.I):
                raw=f"Select {selection[1]} from the {gate[1][0]} dropdown"
        yield raw.strip(), optional or bool(markers), gate, None


def condition_met(test, page):
    name, role, state, negate = test
    if role=="dropdown":
        fields=[item for item in page["elements"] if item.get("tag")=="select"
                and name in (label(item.get("label","")),item.get("name","").casefold())
                and not item.get("disabled") and not item.get("private")]
        if len(fields)!=1:
            return None
        field=fields[0]
        available=field.get("enabledOptions",field.get("options",[]))
        present=any(option.casefold()==state.casefold() for option in available)
        if not present and field.get("optionsTruncated"):
            return None
        return present!=negate
    items = [item for item in page["elements"]
             if " ".join(item.get("label", "").casefold().split()) == " ".join(name.split())
             and (not role or (role == "button" and (item.get("tag") == "button" or item.get("role") in ("button", "submit")))
                  or (role == "link" and (item.get("tag") == "a" or item.get("role") == "link"))
                  or (role == "field" and item.get("tag") in ("input", "textarea", "select")))]
    headings = [heading for heading in page.get("headings", [])
                if role in ("", "heading") and heading["label"].casefold() == name]
    present = bool(items or headings)
    visible = any(not item.get("offscreen") for item in items) or any(heading["visible"] for heading in headings)
    if role == "text":
        present = visible = name in page["text"].casefold()
    if state in ("visible", "shown", "appears", "hidden"):
        current = visible if state != "hidden" else not visible
    elif state in ("enabled", "disabled"):
        current = any(bool(item.get("disabled")) == (state == "disabled") for item in items)
    else:
        current = present if state != "absent" else not present
    return current != negate
