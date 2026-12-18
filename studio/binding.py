"""Deferred reading and navigation goals. Only existing Decision actions reach Playwright."""
import re
from .contract import Decision,read_link,supplied_urls

ROUTE=re.compile(r"^(?:open|visit|navigate to|go to|browse to|head (?:over )?to|jump to|move to|"
                 r"scroll (?:down |up )?to|take me to|follow|explore|locate|expand|access|"
                 r"look for|switch to|find|show me)\s+(?:the |a )?(.+)$",re.I)
TOPIC=re.compile(r"\b(?:section|heading|menu|chapter|anchor|subsection|panel)\b",re.I)
TAB=re.compile(r" (?:in|into) (?:a |the )?(?:new|separate|another) tab$",re.I)
READ=re.compile(r"^(?:extract|identify|collect|list|read|find|gather|retrieve|record|note|describe|"
                r"compare|pull(?: out)?|get|report on|look up|give me|pick out|tell me|determine)\b",re.I)
ORIGINAL=re.compile(r"^(?:return|go back|switch back|switch) to (?:the )?(?:original|first|previous) (?:article|page|document|site)$",re.I)
JOIN=re.compile(r"^(?:locate|find|look for|read the current (?:article|page|document))$",re.I)


def normalize(text):
    return " ".join(text.strip(" \"'“”").casefold().split())


def destination(text):
    value=TAB.sub("",text)
    m=ROUTE.match(value)
    if m:
        value=m[1]
    value=re.sub(r"^(?:linked |link to |section (?:called |titled |on )?|heading (?:called |titled )?)","",value,flags=re.I)
    if re.fullmatch(r"https?://[^\s]+",value.strip(),re.I):
        return value.strip()
    return normalize(re.sub(r" (?:section|heading|page|link|article|chapter|subsection|panel|menu)$","",value,flags=re.I))


def deferred(raw):
    if ORIGINAL.fullmatch(raw):
        return "tab","original",""
    if TAB.search(raw) and ROUTE.match(raw):
        return "new","",destination(raw)
    if re.search(r"\b(?:top|bottom)(?: of the page)?$",raw,re.I):
        return
    if ROUTE.match(raw) and destination(raw) in ("section","page","webpage","article","website","site","menu","heading"):
        return
    if ROUTE.match(raw) and (TOPIC.search(raw) or not READ.match(raw)):
        return "navigate","",destination(raw)
    if ((TOPIC.search(raw) or re.match(r"^(?:navigate|visit|open|switch|scroll|browse|jump|follow)\b",raw,re.I))
            and not READ.match(raw) and
            not re.match(r"^(?:avoid|never|do not|don't|skip|without|verify|confirm|assert)\b",raw,re.I)):
        return "discover","",""


def prepare(obj):
    """Merge unbound clauses into the original check order, retaining semantic obligations."""
    from .methods import METHODS
    from .reporting import OUTPUT
    advanced=any(a in METHODS or a=="double" or a in ("verify heading","verify absent","verify navigation","verify extraction")
                 for a,_ in obj.checks)
    routes=[raw for raw,bound in obj.clauses if not bound and deferred(raw)]
    # Keep established multi-page and fully bound interaction plans intact.
    special=any(TOPIC.search(raw) or TAB.search(raw) or ORIGINAL.match(raw) for raw in routes)
    standard=all(re.match(r"^(?:open|visit|navigate to|go to|browse to|follow|switch to) ",r,re.I)
                 for r in routes)
    linked=any(TAB.search(raw) and re.search(r"\blinked\b|\barticle in\b",raw,re.I) for raw,_ in obj.clauses)
    if not linked and (not routes or (not advanced and standard and (not special or len(routes)>1))):
        return
    from .extraction import parse_spec
    checks,args,instructions=[],{},{}
    specs={}
    clauses=[]
    guards={}
    for pos,(raw,bound) in enumerate(obj.clauses):
        low=normalize(raw)
        next_clause=obj.clauses[pos+1][0] if pos+1<len(obj.clauses) else ""
        if not bound and re.fullmatch(r"inspect (?:the )?(?:current |this )?(?:web)?page",raw,re.I):
            bound=True
            if low in obj.semantic:
                obj.semantic.remove(low)
        elif bound:
            if low in obj.semantic and obj.checks[obj.ranges[pos][0]][0] != "extract":
                obj.semantic.remove(low)
            # Adjacent identical instructions still have distinct objective IDs.
            for source in obj.ranges[pos]:
                i=len(checks)
                kind,value=obj.checks[source]
                checks.append((kind,value))
                if source in obj.arguments:
                    args[i]=obj.arguments[source]
                    if kind=="new" and TAB.search(raw):
                        args[i]=("",destination(raw))
                if source in getattr(obj,"extraction_specs",{}):
                    specs[i]=obj.extraction_specs[source]
                instructions[i]=raw
                if source in obj.guards:
                    guards[i]=obj.guards[source]
        elif JOIN.fullmatch(raw) and (ROUTE.match(next_clause) or READ.match(next_clause)):
            if low in obj.semantic:
                obj.semantic.remove(low)
            bound=True
        elif not OUTPUT.match(raw):
            goal=deferred(raw)
            if not goal and READ.match(raw):
                goal=("extract","text","")
            if not goal and not re.match(r"^(?:press|type|fill|check|uncheck|select|submit|enter|never|avoid|do not|don't|skip|without)\b",raw,re.I):
                # Unfamiliar clauses may be a continuation of a list, or an independent goal.
                if checks and checks[-1][0]=="extract" and not TOPIC.search(raw) and not ROUTE.match(raw):
                    instructions[len(checks)-1]+=", "+raw
                else:
                    goal=("discover","","")
            if goal:
                kind,value,target=goal
                i=len(checks)
                args[i]=(value,target)
                instructions[i]=raw
                checks.append((kind,value))
                if kind=="extract":
                    spec=parse_spec(raw)
                    if spec:
                        specs[i]=spec
                bound=True
                if low in obj.semantic and kind != "extract":
                    obj.semantic.remove(low)
        clauses.append((raw,bound))
    obj.checks,obj.arguments,obj.instructions,obj.clauses=checks,args,instructions,clauses
    obj.extraction_specs=specs
    obj.guards=guards
    obj.dynamic=True


def heading_choice(h,page):
    delta=round(h["y"]-page["scroll"])
    if delta:
        return ("scroll","",delta)
    return ("verify","",h["label"])


def is_url(value):
    return bool(re.fullmatch(r"https?://\S+",value or "",re.I))


def pagination(step,page):
    name=normalize(step.get("target",""))
    if not any(word in name for word in ("next","previous","prev","pagination",
                                         "first page","last page","following page")):
        return []
    direction="previous" if re.search(r"\b(?:previous|prev|back)\b",name) else "next"
    if re.search(r"\bfirst\b",name):
        direction="first"
    elif re.search(r"\blast\b",name):
        direction="last"
    labels={"next":{"next","next page","next ›","next »","›","»",">","next →","→"},
            "previous":{"previous","previous page","prev","‹","«","<","←","previous ←"},
            "first":{"first","first page","« first","|‹"},
            "last":{"last","last page","last »","›|"}}
    matches=[]
    for item in page["elements"]:
        if not read_link(item) or item["href"]==page["url"]:
            continue
        rel=(item.get("rel") or "").lower().split()
        label=normalize(item.get("label",""))
        if direction in rel or (direction=="previous" and "prev" in rel) or label in labels[direction]:
            matches.append(item)
    # Fall back to recognizable labels containing the requested direction.
    if not matches:
        for item in page["elements"]:
            if not read_link(item) or item["href"]==page["url"]:
                continue
            label=normalize(item.get("label",""))
            if direction in label and len(label)<=40:
                matches.append(item)
    return matches


def choices(step,page,task,interactive):
    name=step["target"]
    candidates=[]
    if step["action"]=="navigate" and is_url(name):
        allowed=supplied_urls(task)
        if name in allowed:
            candidates=[("open","",name)]
    if not candidates and step["action"] in ("navigate","discover"):
        for item in pagination(step,page):
            if normalize(item.get("label",""))==normalize(name):
                continue
            candidates.append(("new","",item["href"]) if step["action"]=="new" else ("click",item["id"],""))
    if not candidates and step["action"]!="new" and not is_url(name):
        headings=[h for h in page.get("headings",[]) if normalize(h["label"])==normalize(name)]
        if headings:
            candidates=[heading_choice(h,page) for h in headings]
    if not candidates and not is_url(name):
        links={e["href"]:e for e in page["elements"] if read_link(e)
               and (normalize(e["label"])==normalize(name) or
                    step["action"]=="new" and destination(e["label"])==normalize(name))
               and e["href"]!=page["url"]}
        for href,e in links.items():
            candidates.append(("new","",href) if step["action"]=="new" else ("click",e["id"],""))
    if not candidates and interactive and step["action"]!="new" and not is_url(name):
        candidates=[("click",e["id"],"") for e in page["elements"] if e.get("menu")
                    and normalize(e["label"])==normalize(name) and not e.get("expanded")]
    result=[]
    for action,target,value in candidates:
        try:
            d=Decision(action=action,target=target,value=value,reason="Observed navigation target")
            d.validate_page(page,task,interactive)
            result.append(d)
        except ValueError:
            continue
    return result


def allowed(step,d,page,task,interactive):
    if d.action in ("blocked","finish","vision","inspect"):
        return True
    exact=choices(step,page,task,interactive)
    if exact:
        return any((d.action,d.target,d.value)==(x.action,x.target,x.value) for x in exact)
    if step["action"]=="discover" and d.action=="extract":
        return True
    if step["action"]!="new" and any(heading_choice(h,page)==(d.action,d.target,d.value)
                                     for h in page.get("headings",[])):
        return True
    for item in page["elements"]:
        if d.action=="click" and d.target==item["id"] and step["action"]!="new":
            return read_link(item) or bool(item.get("menu") and not item.get("expanded"))
        if d.action==("new" if step["action"]=="new" else "open") and read_link(item) and item["href"]==d.value:
            return True
    return False


def outcome(step,d,before,after,result):
    if d.action in ("scroll","verify"):
        matches=[h for h in before.get("headings",[]) if heading_choice(h,before)==(d.action,d.target,d.value)]
        exact=[h for h in matches if normalize(h["label"])==step["target"]]
        if len(exact or matches)!=1 or before["url"]!=after["url"]:
            return
        chosen=(exact or matches)[0]
        if any(h["id"]==chosen["id"] and h["label"]==chosen["label"] and h["visible"]
               for h in after.get("headings",[])):
            return chosen["label"]
    if d.action=="extract" and result:
        return "extracted"
    if d.action=="click":
        item=next(e for e in before["elements"] if e["id"]==d.target)
        if item.get("menu"):
            if any(e["id"]==d.target and e.get("expanded") for e in after["elements"]):
                return item["label"]
            return
    if d.action in ("click","open","new") and isinstance(result,dict):
        if d.action=="click":
            item=next(e for e in before["elements"] if e["id"]==d.target)
            expected=item["href"]
        else:
            expected=d.value
        if result.get("requested")==expected and result.get("final")==after["url"] and (
                after["url"]!=before["url"] or d.action=="new" and after.get("active")!=before.get("active")):
            return after["url"]
