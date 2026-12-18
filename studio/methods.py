"""Explicit user methods and their bindings to observed controls."""
import re
from typing import get_args
from .contract import Decision, Key, read_link

METHODS={"compare","choose","change","key","check","uncheck","select","wait","new","tab","close","back","forward","reload","verify form","type"}
KEYS={k.lower():k for k in get_args(Key)}

def label(text):
    return re.sub(r"^the | (?:field|input|dropdown|drop-down|checkbox|radio(?: button)?|button)$","",
                  text.strip(" '\"").lower()).strip()

def method(raw, previous):
    """Return the action, literal argument and target separately."""
    m=re.fullmatch(r"(?:press|hit) (?:the )?(\w+)(?: key)?(?: using (?:the )?keyboard)?(?: (?:in|on) (.+))?",raw,re.I)
    if m and m[1].lower() in KEYS:
        return "key",KEYS[m[1].lower()],label(m[2] or "")
    m=re.fullmatch(r"(?:select|choose) (.+?) (?:from|in) (.+)",raw,re.I)
    if m:
        return "select",m[1].strip("'\""),label(m[2])
    m=re.fullmatch(r"(select|choose|check|uncheck|tick|untick) (.+)",raw,re.I)
    if m and not re.match(r"(the )?(page|results?|status|title|whether|if|that)\b",m[2],re.I):
        if m[1].lower() in ("select","choose"):
            return "choose",m[2].strip("'\""),""
        target=re.sub(r" (?:option|type)$","",label(m[2]))
        return ("uncheck" if m[1].lower() in ("uncheck","untick") else "check"),"",target
    m=re.fullmatch(r"wait (?:until|for) (.+?)(?: appears| to appear| is visible| to be visible)?",raw,re.I)
    if m:
        return "wait","text:"+m[1].strip("'\""),""
    m=re.fullmatch(r"(?:open|follow) (.+?) in (?:a |the )?new tab",raw,re.I)
    if m:
        return "new","",label(m[1])
    m=re.fullmatch(r"(?:switch|return|go back) to (?:the )?(original|first|previous|new|last|second|third) tab",raw,re.I)
    if m:
        return "tab",m[1].lower(),""
    if re.fullmatch(r"close (?:the )?(?:current |new |active )?tab",raw,re.I):
        return "close","",""
    m=re.fullmatch(r"(?:go|navigate) (back|forward)(?: in history)?",raw,re.I)
    if m:
        return m[1].lower(),"",""
    if re.match(r"(?:verify|assert|confirm)\b",raw,re.I) and (
            re.search(r"\b(?:both\s+|all\s+)?(?:(?:entered|selected|submitted|filled|provided|saved|updated)"
                      r"(?:\s*(?:,|and|&)\s*)?)+\s*(?:information|values|details|data|fields)\b",raw,re.I)
            or re.search(r"\bsubmission (?:confirmation|result|details|information)\b",raw,re.I)):
        return "verify form","",""
    if previous=="fill" and not re.match(
            r"^(?:fill|type|enter|input|click|double[- ]click|press|hit|select|choose|check|uncheck|tick|untick|"
            r"wait|open|follow|switch|return|close|verify|assert|confirm|submit|replace|change|update|set|"
            r"search|scroll|extract|identify|collect|list|read|find|gather|report|capture|take|generate|"
            r"locate|inspect|present|provide|write|explain|analy[sz]e|never|avoid|do not|don't|ignore|skip)\b",
            raw,re.I):
        m=re.fullmatch(r"([\w -]{1,60}) with (.+)",raw,re.I)
        if m:
            return "fill",m[2].strip("'\""),label(m[1])
        m=re.fullmatch(r"(.+?) as ([\w -]{1,60})",raw,re.I)
        if m:
            return "fill",m[1].strip("'\""),label(m[2])
    return None


def matches(step,item):
    if item.get("private") or item.get("disabled"):
        return False
    kind=step["action"]
    target=step["target"]
    role=item.get("role")
    name=" ".join(item.get("label","").casefold().split())
    if kind=="select":
        available=item.get("enabledOptions")
        return (item.get("tag")=="select" and (name==target or name.startswith(target+" ") or item.get("name")==target)
                and (available is None or any(v==step["value"] for v in available)))
    if kind=="verify" and step.get("scope")=="input" and step.get("value") in ("checked","unchecked"):
        return role in ("checkbox","radio") and target in (name, item.get("name","").casefold())
    if kind in ("check","uncheck"):
        if role not in ("checkbox","radio") or (kind=="uncheck" and role=="radio"):
            return False
        group=item.get("name","").lower()
        return target in (name,f"{name} {group}",f"{group} {name}",str(item.get("value","")).casefold())
    if kind=="new":
        short=re.sub(r"^(?:open |view )| in (?:a |the )?new tab$","",name)
        return read_link(item) and target in (name,short,item["href"])
    if kind=="key":
        return bool(target) and target in name and item.get("tag") in ("input","textarea","select","button") and (
            not step.get("key_field") or item.get("tag") in ("input","textarea","select"))
    if kind in ("click","double"):
        alias=re.sub(r"\b(?:dynamic|the) +","",target)
        return (not target or target==name or alias==name) and (item.get("tag") not in ("textarea","select","input")
                or role in ("button","submit","checkbox","radio","reset"))
    return ((not target or target in name) and item.get("tag") in ("input","textarea",None)
            and role not in ("checkbox","radio","submit","button","file","hidden","reset"))


def bound_choice(step,page,task,interactive,submission):
    action=step["action"]
    value=step["value"]
    target=""
    if action=="close" and step.get("target"):
        if step["target"] not in page.get("title","").casefold() and step["target"] not in page["url"].casefold():
            return []
    if step.get("scope")=="submission":
        if (not submission or submission.get("mismatched_fields") or not submission.get("marker")
                or not (submission.get("verified") or submission.get("submitted"))):
            return []
        value=submission["marker"]
    elif action=="tab":
        index={"original":0,"first":0,"second":1,"third":2,"previous":max(0,page["active"]-1),
               "current":page["active"],"active":page["active"],
               "new":len(page["tabs"])-1,"last":len(page["tabs"])-1}[value]
        if not 0 <= index < len(page["tabs"]):
            return []
        value=index
    elif action=="new":
        links={e["href"] for e in page["elements"] if matches(step,e)}
        if len(links)!=1:
            return []
        value=links.pop()
    elif action not in ("close","back","forward","reload","wait","compare"):
        controls=[e for e in page["elements"] if matches(step,e)]
        if len(controls)!=1:
            return []
        target=controls[0]["id"]
    try:
        d=Decision(action=action,target=target,value=value,reason="Match requested interaction to observed control")
        d.validate_page(page,task,interactive)
        return [d]
    except ValueError:
        return []

def resolve_choice(step,page):
    """Use actual option labels, group names and control roles; ambiguity has no default."""
    target=step["target"]
    wanted=step["value"].casefold()
    options=[]
    group_present = any(target and (target in " ".join(e.get("label","").casefold().split()) or
                          target == e.get("name","").casefold()) for e in page["elements"])
    for e in page["elements"]:
        if e.get("disabled") or e.get("private"):
            continue
        name=" ".join(e.get("label","").casefold().split())
        group=e.get("name","").casefold()
        if target and target not in name and target!=group:
            if group_present or e.get("role") not in ("checkbox","radio") or name != wanted:
                continue
        if e.get("tag")=="select":
            for option in e.get("options",[]):
                if option.casefold()==wanted:
                    options.append(("select",option,name))
        elif e.get("role") in ("checkbox","radio"):
            if matches(dict(action="check",target=re.sub(r" (?:option|type)$","",wanted)),e):
                options.append(("check","",name))
        elif step["action"]=="change" and matches(dict(action="fill",target=target),e):
            options.append(("fill",step["value"],name))
    if len(options)==1:
        action,value,name=options[0]
        step.update(action=action,value=value,target=name)
        return True
    return False
