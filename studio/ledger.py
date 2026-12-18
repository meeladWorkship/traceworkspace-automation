"""Append-only browser facts. The dashboard evidence list indexes successful facts."""
from copy import deepcopy
import re
from .methods import method, METHODS, label as control_label
from .workflow import expand, instruction_clauses, unquoted
from .extraction import structured as structured_extraction, parse_spec
from .visual import supports_expectation

_RESTRICTION = re.compile(
    r"^(?:avoid|skip|without|never|do not|don't|ignore|interact only|only interact|restrict|limit|"
    r"use only|focus only on|stay (?:on|within))\b", re.I)
_IMPERATIVE = re.compile(
    r"^(?:fill|type|enter|input|click|double[- ]click|press|hit|select|choose|check|uncheck|tick|untick|"
    r"wait|open|follow|switch|return|close|verify|assert|confirm|submit|replace|change|update|set|search|"
    r"scroll|extract|identify|collect|list|read|find|gather|record|report|capture|take|generate|locate|"
    r"inspect|present|provide|write|explain|analy[sz]e|if|unless|when|otherwise)\b", re.I)


def _split_outside(text, pattern):
    mask = unquoted(text)
    match = re.search(pattern, mask, re.I)
    if not match:
        return None
    return text[:match.start()], text[match.end():]


def _field_label(text):
    value = clean(text or "")
    value = re.sub(r"^the ", "", value)
    value = re.sub(r" (?:field|input|box|textbox|text box|area)$", "", value)
    return value.strip()


def _value(text):
    return (text or "").strip(" .!?\n\t'\"“”")


def _split_list(text, pattern=r"\s+and\s+|,\s*"):
    """Split a coordinated list without touching quoted literals."""
    mask = unquoted(text)
    parts, start = [], 0
    for match in re.finditer(pattern, mask, re.I):
        part = text[start:match.start()].strip()
        if part:
            parts.append(part)
        start = match.end()
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts or [text]


def control(state, target):
    return next((e for e in state.get("elements", []) if e["id"] == target), {})


def snapshot(state, target, image):
    return dict(url=state["url"], tab=state.get("active"), text=state["text"], scroll=state.get("scroll"),
                control=control(state, target), image=image)


class Ledger:
    def __init__(self, job):
        self.job = job
        self.actions = job.data.setdefault("actions", [])
        self.evidence = job.data["evidence"]
        self.observations = job.data.setdefault("observations", [])

    def observe(self, state):
        if not self.observations or self.observations[-1] != state:
            self.observations.append(deepcopy(state))
        return len(self.observations)-1

    def append(self, step, decision, before, after, result, images, failure=None, suffix="", proof=None):
        target = decision.target
        item = control(before, target)
        name = item.get("label") or item.get("role") or ""
        fact = dict(id=f"{self.job.id}/{step}{suffix}", step=step, action=decision.action,
                    target=target, name=name, parameters={"value":decision.value},
                    url=(after or before)["url"], outcome="failed" if failure else "verified",
                    before=snapshot(before, target, images[0]),
                    after=snapshot(after, target, images[1]) if after else None)
        fact["before"]["observation"] = self.observe(before)
        if after is not None:
            fact["after"]["observation"] = self.observe(after)
        if failure:
            fact["error"] = failure
            if result is not None:
                fact["result"] = result
        else:
            if result is None:
                result = dict(changed=[key for key in after if before.get(key)!=after[key]])
            fact["result"] = result
            if proof is not None:
                fact["proof"]=dict(proof,action_id=fact["id"])
            if decision.action == "extract":
                fact["format"] = decision.value
        self.actions.append(deepcopy(fact))
        if not failure and decision.action not in ("inspect","vision"):
            self.evidence.append(deepcopy({k:v for k,v in fact.items() if k not in ("before","after")}))

    def planner_data(self):
        # Only incidental log prose is windowed. Preserve named interactions and proofs.
        return dict(done=sorted({e["action"] for e in self.evidence}),
                    verified=[str(e["result"]) for e in self.evidence if e["action"]=="verify"],
                    interactions=[[e["step"],e["action"],e["name"],e["parameters"]["value"]]
                                  for e in self.evidence if e["target"] and e["action"]!="wait"])

    def review_data(self):
        # Preserve IDs, targets, parameters and exact results regardless of planning window.
        actions = []
        for fact in self.actions:
            entry = {k:v for k,v in fact.items() if k not in ("before","after","result")}
            if fact["action"] in ("click","double","key") and fact["after"]:
                entry["before"] = fact["before"]
                entry["after"] = fact["after"]
            actions.append(entry)
        return deepcopy(dict(actions=actions, evidence=[
            dict(index=i, **e) for i,e in enumerate(self.evidence,1)]))


def clean(text):
    return " ".join(text.strip(" .!?\n\t'\"“”").casefold().split())


class Objectives:
    """Bind explicit instructions to facts. Leave uncovered clauses for semantic review."""
    def __init__(self, task):
        self.checks = []
        self.arguments = {}
        self.instructions = {}
        self.clauses = []
        self.ranges = []
        self.compound = False
        self.semantic = []
        self.restrictions = []
        self.extraction_specs = {}
        self.guards = {}
        self.errors = []
        self.intentional = False
        self.task = task
        fields = [v for k,v in task.model_extra.items() if k.lower() in
                  {"task","tasks","instruction","instructions","goal","objectives","objective","prompt"}]
        for field in fields:
            for text in (field if isinstance(field,list) else [field]):
                if not isinstance(text,str):
                    self.semantic.append(str(text))
                    continue
                for raw, optional, gate, error in instruction_clauses(text):
                    if error:
                        if optional:
                            self.intentional=True
                        else:
                            self.errors.append(error)
                        continue
                    if clean(raw):
                        self.intentional |= optional or gate is not None
                        semantic_count = len(self.semantic)
                        index=len(self.checks)
                        prior=self.checks[-1][0] if self.checks else ""
                        last=next((self.arguments[i][0] for i in reversed(range(index))
                                   if self.checks[i][0] in ("fill","change","type")),None)
                        if prior=="wait" and index-1 in self.arguments:
                            argument=self.arguments[index-1][0]
                            if isinstance(argument,str) and argument.startswith("text:"):
                                last=argument[5:]
                        expanded=expand(raw,prior,last)

                        # A search replacement followed directly by a
                        # result assertion requires a fresh submission.
                        # Preserve explicit submissions and field-only edits.
                        if (
                            expanded
                            and expanded[0][0] == "verify"
                            and not expanded[0][2]
                            and prior == "change"
                            and index > 0
                            and clean(self.arguments[index-1][1]) == "search"
                            and index-1 not in self.guards
                            and not optional
                            and gate is None
                            and re.fullmatch(
                                r"(?:verify|assert|confirm) (?:the )?"
                                r"(?:updated |new |displayed |visible )?"
                                r"(?:search )?results?",
                                raw, re.I
                            )
                        ):
                            expanded = [
                                ("key", "Enter", "search"),
                                *expanded
                            ]

                        self.compound |= len(expanded)>1
                        for action,value,target in expanded:
                            self.arguments[len(self.checks)]=(value,target)
                            self.checks.append((action,clean(target if action=="click" else value)))
                        if not expanded:
                            self.add(clean(raw),raw)
                        if optional or gate is not None:
                            del self.semantic[semantic_count:]
                            if index == len(self.checks) and gate is not None and not optional:
                                self.errors.append("Unsupported action in conditional instruction")
                            if index == len(self.checks):
                                continue
                            for i in range(index,len(self.checks)):
                                self.guards[i]=(optional,gate)
                        self.ranges.append(range(index,len(self.checks)))
                        self.clauses.append((raw,len(self.checks)>index))
                        for i in range(index,len(self.checks)):
                            self.instructions[i]=raw
        if not fields or not self.checks and not self.semantic and not self.intentional:
            self.semantic.append("Check the supplied task data")

    def add(self, clause, raw):
        if _RESTRICTION.match(clause):
            self.restrictions.append(clause)
            return
        if (re.fullmatch(r"(?:skipped|failed|completed) (?:actions|steps|objectives)",clause)
                and self.clauses and re.match(r"^report\b",self.clauses[-1][0],re.I)):
            return
        # A DOM observation precedes every action. A resolved control proves discovery.
        if re.fullmatch(r"(?:inspect|open) (?:the )?(?:current |this )?(?:web)?page|report (?:the )?results",clause):
            return
        if re.fullmatch(r"(?:find|locate) (?:the )?.+ (?:field|input|button)",clause):
            kind = "button" if clause.endswith("button") else "field"
            self.checks.append(("locate "+kind,re.sub(r"^(?:find|locate) (?:the )?| (?:field|input|button)$","",clause)))
            return
        # Explicit data entry forms: Fill <field> with <value>,
        # Enter <value> as <field>, Enter <value> into <field>.
        m = re.match(r"^(fill|type|enter|input)\s+(.+)$",raw.strip(),re.I)
        if m:
            verb=m[1].lower()
            body=m[2].strip()
            field=value=None
            split=_split_outside(body,r"\s+with\s+")
            if split:
                field,value=split
            else:
                split=_split_outside(body,r"\s+as\s+")
                if split:
                    value,field=split
                else:
                    split=_split_outside(body,r"\s+(?:in|into)\s+")
                    if split:
                        value,field=split
            if field is None:
                value,field=body,""
            value=_value(value)
            if clean(value) in ("the query","query","the value","the search term") and self.task.model_extra.get("query"):
                value=str(self.task.model_extra["query"])
            label=_field_label(field)
            if not label and self.checks:
                if self.checks[-1][0]=="locate field":
                    label=self.checks[-1][1]
                elif self.checks[-1][0]=="clear":
                    label=self.arguments[len(self.checks)-1][1]
            self.arguments[len(self.checks)]=(value,label)
            self.checks.append(("type" if verb=="type" else "fill",clean(value)))
            return
        # Selection/choice: native <select> with from/in; radio/checkbox group
        # with as; coordinated values become one objective per option. A
        # coordinated list of "value as field" pairs keeps each field binding.
        m = re.match(r"^(select|choose)\s+(.+)$",raw.strip(),re.I)
        if m:
            body=m[2].strip()
            selections=[]
            split=_split_outside(body,r"\s+(?:from|in)\s+")
            if split:
                values,field=split
                segments=_split_list(values)
                selections=[(segment,_field_label(field),"select",field) for segment in segments]
            else:
                segments=_split_list(body)
                pairs=[_split_outside(segment,r"\s+as\s+") for segment in segments]
                if len(segments)>1 and all(pair is not None for pair in pairs):
                    selections=[(_value(value),_field_label(field),"choose",field)
                                for value,field in pairs]
                else:
                    split=_split_outside(body,r"\s+as\s+")
                    if split:
                        values,field=split
                    else:
                        values,field=body,""
                    options=_split_list(values) if re.search(r"\s+and\s+|,",unquoted(values),re.I) else [values]
                    selections=[(option,_field_label(field) if field else "","choose",field)
                                for option in options]
            added=False
            for option,target,kind,field in selections:
                value=_value(option)
                if not value:
                    continue
                arg_target=target if kind=="choose" else control_label(field)
                self.arguments[len(self.checks)]=(value,arg_target)
                self.checks.append((kind,clean(value)))
                added=True
            if added:
                return
        # Continuation of the previous input instruction after clause splitting:
        # "Last Name with User" or "email as ada@example.org".
        if self.checks and self.checks[-1][0] in ("fill","type") and not _IMPERATIVE.match(clause):
            pair=None
            split=_split_outside(raw,r"\s+with\s+")
            if split:
                pair=(_field_label(split[0]),_value(split[1]))
            else:
                split=_split_outside(raw,r"\s+as\s+")
                if split:
                    pair=(_field_label(split[1]),_value(split[0]))
            if pair and pair[0] and len(pair[0])<=80 and pair[1]:
                label,value=pair
                self.arguments[len(self.checks)]=(value,label)
                self.checks.append(("fill",clean(value)))
                return
        explicit=method(raw,self.checks[-1][0] if self.checks else "")
        if explicit:
            action,value,target=explicit
            self.arguments[len(self.checks)]=(value,target)
            self.checks.append((action,clean(value)))
            return
        m = re.fullmatch(r"clear(?: (?:the )?(.+))?",clause)
        if m:
            label=re.sub(r"(?:^| )(?:field|input|box|textbox)$","",m[1] or "")
            self.arguments[len(self.checks)]=("",label)
            self.checks.append(("clear",""))
            return
        m = re.fullmatch(r"(double[- ]click|click|press)(?: (?:on )?(?:the )?(.+))?",clause)
        if m and m[1]!="press":
            name = re.sub(r"(?:^| )(?:button|link)$","",m[2] or "")
            self.checks.append(("click" if m[1]=="click" else "double",clean(name)))
            return
        if re.fullmatch(r"(?:scroll|return|go back|scroll back)(?: (?:to )?(?:the )?(?:page )?(?:top|bottom|up|down)(?: of (?:the )?(?:(?:first|current|this) )?page)?)?",clause):
            edge = re.search(r"\b(top|bottom|up|down)\b",clause)
            self.checks.append(("scroll",edge[1] if edge else ""))
            return
        m = re.fullmatch(r"extract (?:the )?(?:page )?(text|links|tables)",clause)
        if m:
            self.checks.append(("extract",m[1]))
            return
        spec = structured_extraction(raw)
        if spec:
            index = len(self.checks)
            self.arguments[index] = (spec["format"], spec.get("entity", ""))
            self.checks.append(("extract", spec["format"]))
            self.extraction_specs[index] = spec
            return
        if re.match(r"^(?:verify|confirm|assert)\b",raw.strip(),re.I):
            body=re.sub(r"^(?:verify|confirm|assert)\s+(?:that\s+)?","",raw.strip(),flags=re.I)
            plain=re.sub(r"\s*[.!?]+$","",body.strip())
            if re.fullmatch(r"(?:the )?(.+?) (?:information|details|contents?|data) (?:remains?|is still) visible",plain,re.I):
                self.arguments[len(self.checks)]=("","")
                self.checks.append(("verify extraction",""))
                return
            if (re.fullmatch(r"(?:the )?navigation(?: (?:succeeded|is correct|worked|is verified|was successful))?",plain,re.I)
                    or re.fullmatch(r"(?:the )?(?:(?:next|second|third|first|new|current|destination|resulting|requested|target) )?page (?:is|was|has been) (?:displayed|shown|loaded|visible|opened|navigated)(?: successfully)?",plain,re.I)):
                self.arguments[len(self.checks)]=("navigation","")
                self.checks.append(("verify navigation",""))
                return
            roles=r"button|link|heading|field|text|element|input|image|checkbox|dropdown|option|label|form|table|list|menu|tab"
            absent=None
            stripped=re.sub(r"\s+on\s+(?:the\s+)?(?:page|screen)$","",plain,flags=re.I)
            negative=re.fullmatch(
                r"(?:there\s+)?(?:is|are)\s+no\s+(.+)",stripped,re.I)
            if not negative:
                negative=re.fullmatch(r"no\s+(.+)",stripped,re.I)
            if negative:
                rest=negative[1].strip()
                trailing=re.fullmatch(r"(.+?)\s+"
                    r"(?:exists?|is\s+present|is\s+visible|appears?|is\s+displayed|can\s+be\s+found)",rest,re.I)
                if trailing:
                    rest=trailing[1].strip()
                leading=re.fullmatch(r"("+roles+r")\s+"
                    r"(?:(?:named|called|labell?ed)\s+|with\s+(?:the\s+)?(?:text|name|label)\s+)?(.+)",rest,re.I)
                if leading:
                    absent=(leading[1].lower(),leading[2])
                else:
                    ending=re.fullmatch(r"(.+?)\s+("+roles+r")",rest,re.I)
                    absent=(ending[2].lower(),ending[1]) if ending else ("element",rest)
            else:
                missing=re.fullmatch(
                    r"(?:the\s+)?(.+?)\s+(?:does\s+not\s+exist|does\s+not\s+appear|"
                    r"is\s+not\s+present|is\s+not\s+visible|is\s+not\s+displayed|"
                    r"is\s+absent|is\s+hidden)",stripped,re.I)
                if missing:
                    rest=missing[1].strip()
                    ending=re.fullmatch(r"(.+?)\s+("+roles+r")",rest,re.I)
                    if ending:
                        absent=(ending[2].lower(),ending[1])
                    else:
                        leading=re.fullmatch(r"("+roles+r")\s+(.+)",rest,re.I)
                        absent=(leading[1].lower(),leading[2]) if leading else ("element",rest)
            if absent:
                role,name=absent
                name=_value(name).strip("'\"“”")
                if name:
                    spec=role+":"+clean(name)
                    self.arguments[len(self.checks)]=(spec,"")
                    self.checks.append(("verify absent",spec))
                    return
            heading_name=None
            if re.fullmatch(r"(?:the\s+)?(?:page\s+)?heading",plain,re.I):
                heading_name=""
            else:
                heading=re.fullmatch(
                    r"(?:the\s+)?(.+?)\s+heading(?:\s+(?:is|appears|is\s+displayed|is\s+shown|"
                    r"is\s+visible|is\s+present))?(?:\s+(?:visible|shown|displayed|present))?",plain,re.I)
                if heading and clean(heading[1])!="page":
                    heading_name=heading[1]
                else:
                    heading=re.fullmatch(
                        r"(?:the\s+)?heading\s+(?:(?:named|called|titled)\s+|"
                        r"with\s+(?:the\s+)?(?:text|name|label)\s+)?(.+)",plain,re.I)
                    if heading:
                        candidate=re.sub(r"\s+(?:is|appears|is\s+displayed|is\s+shown|"
                            r"is\s+visible|is\s+present)(?:\s+(?:visible|shown|displayed|present))?$","",heading[1],flags=re.I)
                        heading_name=candidate.strip()
            if heading_name is not None:
                name=_value(heading_name).strip("'\"“”")
                self.arguments[len(self.checks)]=(name,"")
                self.checks.append(("verify heading",clean(name)))
                return
        checkbox = re.fullmatch(r"(?:verify|confirm|assert) (?:that )?(?:the )?(.+?) (?:is|remains) (checked|unchecked)", raw, re.I)
        if checkbox:
            self.arguments[len(self.checks)]=(checkbox[2].casefold(),clean(checkbox[1]))
            self.checks.append(("verify input",checkbox[2].casefold()))
            return
        m = re.fullmatch(r"(?:verify|confirm|assert) (?:that )?(.+)",clause)
        if m:
            body=re.sub(r"^(?:verify|confirm|assert) (?:that )?","",raw,flags=re.I)
            parts=re.split(r"\s+(?:contains?|shows?|includes?|displays?|equals?|is|reads?)\s+",body,maxsplit=1,flags=re.I)
            subject=clean(parts[0]) if len(parts)>1 else ""
            literal=parts[-1]
            field=re.search(r"\b(?:input|field|textbox|text box)\b",subject)
            if len(parts)>1 or re.fullmatch(r"\w+",literal) and clean(literal)!="results":
                value=literal.strip().strip("'\"“”")
                label=""
                if field:
                    if clean(literal)=="empty" and literal.casefold()=="empty":
                        value=""
                    label=re.sub(r"^(?:the |value of |current )+","",subject)
                    label=re.sub(r"(?:^| )(?:input|field|textbox|text box|value)+.*$","",label).strip()
                self.arguments[len(self.checks)]=(value,label)
                self.checks.append(("verify input" if field else "verify",clean(value)))
                return
        # A list of extraction formats shares the verb. Do not review after only
        # the first format, or infer formats from free-form extraction subjects.
        if (clause in ("text","links","tables") and self.checks and self.checks[-1][0]=="extract"
                and self.instructions.get(len(self.checks)-1,"").casefold().split()[-1:] in
                    (["text"],["links"],["tables"])):
            self.checks.append(("extract",clause))
            return
        if clause.startswith("extract ") and any(a in METHODS for a,_ in self.checks):
            self.checks.append(("extract","text"))
        self.semantic.append(clause)

    def pending(self, evidence, retained):
        return {a for _,a,_ in self.outstanding(evidence,retained)}

    def outstanding(self, evidence, retained):
        missing = []
        last_input = last_click = last_scroll = 0
        used = set()
        for index,(action,value) in enumerate(self.checks):
            def matches(e):
                a, result = e["action"], e["result"]
                name = clean(e.get("name",""))
                if action.startswith("locate "):
                    relevant = ("click","double") if action=="locate button" else ("fill","type","clear","select","key")
                    return a in relevant and value in name
                if action in ("verify heading","verify absent","verify navigation","verify extraction"):
                    scope=action.split(" ",1)[1]
                    return (a=="verify" and e.get("proof",{}).get("scope")==scope
                            and value in clean(str(result)))
                if action=="verify form":
                    return a=="verify" and not e["target"] and any(
                        x["step"]<e["step"] and isinstance(x["result"],dict)
                        and (sub:=x["result"].get("submission",{}))
                        and not sub.get("mismatched_fields") and sub.get("marker")
                        and (sub.get("verified") or sub.get("submitted")) for x in evidence)
                if action=="fill":
                    label=self.arguments[index][1]
                    return (a in ("fill","type") and clean(result[1])==value
                            and (not label or label in name))
                if action in ("clear","verify input"):
                    expected,label=self.arguments[index]
                    return (a==("verify" if action=="verify input" else "clear") and bool(e["target"])
                            and (not label or label in name) and result[1]==expected)
                if action in ("choose","change"):
                    return a in ("check","select","fill") and (clean(e["parameters"]["value"])==value or
                        (a=="check" and clean(e.get("name","")) in value))
                if a!=action:
                    return False
                if a in ("click","double"):
                    return (not value or name==value) and e["step"]>last_input
                if a=="verify":
                    return (not e["target"] and e["step"]>=last_click
                            and value in clean(result))
                if a=="compare":
                    return supports_expectation(result,value) and all(image in retained for image in result["images"])
                if a=="screenshot":
                    return result["image"] in retained and e["step"]>max(last_scroll,last_click)
                if a=="extract":
                    return e["format"]==value and e["step"]>last_click
                if a=="scroll":
                    if value in ("top","bottom"):
                        return result["boundary"] in (value,"both")
                    if value in ("up","down"):
                        return (result["after"]-result["before"])*(1 if value=="down" else -1)>0
                return True
            match = next((e for e in evidence if (action,e["id"]) not in used and matches(e)),None)
            if match:
                used.add((action,match["id"]))
            if not match:
                missing.append((index,action,value))
            elif action=="fill":
                last_input=match["step"]
            elif action in ("click","double"):
                last_click=match["step"]
            elif action=="scroll":
                last_scroll=match["step"]
        return missing
