"""Ordered page requirements backed by unique entries in the execution ledger."""
import re
from . import binding
from .contract import Decision, read_link
from .ledger import clean, control
from .verification import requested_fields
from .planning import alternatives
from .methods import METHODS, matches, bound_choice, resolve_choice
from .visual import supports_expectation
from .workflow import condition_met, instruction_clauses, validate
from .extraction import parse_spec
from .reporting import FIELDS

NAV = re.compile(r"^(?:open|visit|navigate to|go to|return to|follow|browse to|switch to|click(?: on)?)\s+(?:the\s+)?(.+)$",re.I)
READ = re.compile(r"^(?:extract|identify|collect|list|read|find|gather|retrieve|record|note|describe|compare)\b",re.I)


def directives(task):
    for key,field in task.items():
        if key.lower() not in FIELDS:
            continue
        for line in field if isinstance(field,list) else [field]:
            if not isinstance(line,str):
                continue
            for text, optional, gate, error in instruction_clauses(line):
                if optional or gate or error:
                    continue
                if re.fullmatch(r"(?:return|go back|scroll back) to (?:the )?(top|bottom)(?: of the page)?",text,re.I):
                    yield "scroll",re.search(r"\b(top|bottom)\b",text,re.I)[1].lower(),text
                    continue
                match=NAV.match(text)
                if match and (not text.lower().startswith("click") or text.lower().endswith((" link"," section"," page"))):
                    label=re.sub(r"\s+(?:section|page|link|tab)$","",match[1],flags=re.I).strip("'\"“”")
                    if clean(label) not in ("page","website","webpage","homepage","site","url"):
                        yield "navigate",label,text
                elif READ.match(text):
                    fmt=re.fullmatch(r"extract (?:the )?(?:page )?(links|tables|text)",text,re.I)
                    yield "extract",fmt[1].lower() if fmt else "",text
                elif re.match(r"^(verify|assert|confirm)\b",text,re.I):
                    yield "verify","",text
                elif re.match(r"^(?:take |capture |save |create )?(?:a |the )?(?:final )?screen ?shot\b",text,re.I):
                    yield "screenshot","",text
                elif re.match(r"^scroll\b",text,re.I):
                    edge=re.search(r"\b(top|bottom)\b",text,re.I)
                    yield "scroll",edge[1].lower() if edge else "",text


class Progress:
    def __init__(self,task,job,objectives):
        parsed=list(directives(task))
        self.steps=[]
        self.cursor=0
        self.source=None
        self.uncited=set()
        self.job=job
        self.dynamic=getattr(objectives,"dynamic",False)
        self.guards=objectives.guards
        self.branches={}
        self.locked_branches=set()
        self.advanced=self.dynamic or bool(self.guards) or any(
            k in METHODS or k=="double" or k in ("verify heading","verify absent","verify navigation","verify extraction")
            for k,_ in objectives.checks)
        self.submission=None
        self.recoveries=set()
        routes=[i for i,(action,_,_) in enumerate(parsed) if action=="navigate"]
        self.errors=objectives.errors+validate([],objectives.clauses,objectives.instructions,strict=False)
        self.sequence=False
        self.objectives=objectives
        self.observations=job.data["observations"]
        if not self.advanced and (len(routes)>=2 or (routes and any(a=="extract" for a,_,_ in parsed[:routes[0]]))):
            for action,value,text in parsed:
                self.add(action,value,text)
        else:
            kinds=[kind for kind,_ in objectives.checks]
            self.sequence=self.advanced or bool({"clear","verify input"} & set(kinds)) or any(
                kinds.count(kind)>1 for kind in ("fill","click","double","verify","scroll"))
            if not self.sequence:
                return
            field=""
            for index,(kind,expected) in enumerate(objectives.checks):
                if kind.startswith("locate "):
                    if kind=="locate field":
                        field=expected
                    continue
                value,label=objectives.arguments.get(index,(expected,""))
                if kind in ("fill","type","clear","verify input","key"):
                    field=label or field
                    label=field
                    objectives.arguments[index]=(value,label)
                elif kind in ("click","double"):
                    label,value=expected,""
                if kind in ("verify heading","verify absent","verify navigation","verify extraction"):
                    scope=kind.split(" ",1)[1]
                    self.add("verify",expected,objectives.instructions[index],target="",
                             scope=scope,check=index)
                    continue
                extra={}
                if kind=="extract" and index in getattr(objectives,"extraction_specs",{}):
                    extra["extraction_spec"]=objectives.extraction_specs[index]
                self.add("verify" if kind in ("verify input","verify form") else kind,value,
                         objectives.instructions[index],target=label,
                         scope="input" if kind=="verify input" else "submission" if kind=="verify form" else "visible" if kind=="verify" else None,
                         check=index,**extra)
        if self.sequence:
            self.errors=objectives.errors+validate(self.steps,objectives.clauses,objectives.instructions,strict=self.advanced)
        if self.dynamic:
            job.article_reading=True
            job.binding_terms=[s["target"] for s in self.steps if s["target"]]
        elif any(s["action"]=="navigate" and binding.TOPIC.search(s["instruction"]) for s in self.steps):
            job.binding_terms=[s["value"] for s in self.steps if s["action"]=="navigate"]
        if self.guards:
            terms=[gate[1][0] for _,gate in self.guards.values() if gate]
            job.binding_terms=list(dict.fromkeys([*getattr(job,"binding_terms",[]),*terms]))
        job.data["objectives"]=self.steps
        self.transition(self.active,"active")

    def guard(self):
        return self.guards.get(self.active.get("check")) if self.active else None

    def applicable(self,page):
        rule=self.guard()
        if not rule or not rule[1]:
            return True
        _,(branch,test,invert)=rule
        if branch not in self.locked_branches:
            self.branches[branch]=condition_met(test,page)
        result=self.branches[branch]
        return None if result is None else result != invert

    def dispatchable(self,page):
        if not self.applicable(page):
            return False
        _,gate=self.guard()
        if not gate:
            return True
        current=condition_met(gate[1],page)
        return current is not None and current!=gate[2]

    def skip(self,reason,lock=False):
        if lock and (rule:=self.guard()) and rule[1]:
            self.locked_branches.add(rule[1][0])
        self.active["skip_reason"]=reason
        self.transition(self.active,"skipped")
        self.cursor+=1
        if self.active:
            self.transition(self.active,"active")

    def skip_inapplicable(self,page,task,interactive):
        while (rule:=self.guard()):
            optional,_=rule
            if self.applicable(page) is None:
                break
            if not self.dispatchable(page):
                self.skip("Condition not met",lock=True)
            elif optional and len(self.choices(page,task,interactive))!=1:
                self.skip("No unique executable optional action")
            else:
                break

    @staticmethod
    def verify_marker(step):
        return "@verify:"+step["scope"]+":"+step["value"]

    def add(self,action,value,text,**details):
        previous=len(self.steps)
        if action=="extract" and "extraction_spec" not in details:
            spec=parse_spec(text)
            if spec:
                details=dict(details,extraction_spec=spec)
        self.steps.append(dict(id=previous+1,depends_on=[previous] if previous else [],
                               action=action,value=value,instruction=text,status="pending",
                               transitions=["pending"],**details))

    def deferred(self):
        step=self.active
        return bool(step and (step.get("deferred") or
                    self.dynamic and step["action"] in ("navigate","discover","new")))

    def field_action(self):
        step=self.active
        return step["action"] in ("choose","change","fill","type","clear","click","double","key","select","check","uncheck","new") or step.get("scope")=="input"

    def target_matches(self,item):
        if self.active["action"] in ("choose","change"):
            return resolve_choice(self.active.copy(),{"elements":[item]})
        return matches(self.active,item)

    def recovery_scroll(self,page):
        # Previous snapshots give scroll positions only. IDs always come from the current DOM.
        key=(self.active["id"],page["url"])
        seen={y for i,url,y in self.recoveries if (i,url)==key}
        y=page.get("scroll",0)
        if len(seen)>=4 or y in seen or any(map(self.target_matches,page["elements"])):
            return None
        for old in reversed(self.observations):
            if old["url"]!=page["url"] or old.get("active")!=page.get("active"):
                continue
            dest=old.get("scroll",0)
            if dest not in seen and int(dest-y) and any(map(self.target_matches,old["elements"])):
                return Decision(action="scroll",target="",value=int(dest-y),reason="Return to known control")
        # Search only in the unvisited direction. Never bounce between boundaries.
        maximum=page.get("scrollMax",0)
        if y<maximum and (not seen or max(seen)<y):
            return Decision(action="scroll",target="",value="down",reason="Inspect next viewport")
        if y>0 and (not seen or min(seen)>y):
            return Decision(action="scroll",target="",value="up",reason="Inspect preceding viewport")
        return None

    def sequence_conflict(self,d,page):
        step=self.active
        if self.deferred():
            return not binding.allowed(step,d,page,self.job.task,self.job.interactive)
        if d.action=="scroll" and self.field_action():
            if self.guard():
                return True
            recovery=self.recovery_scroll(page)
            return not recovery or d.value!=recovery.value
        if step["action"] in ("choose","change"):
            return d.action not in ("blocked","finish","inspect","vision")
        if self.advanced and d.action not in ("blocked","finish","inspect","vision"):
            if d.action!=step["action"]:
                return True
            if step["action"] in METHODS or step["scope"]=="submission":
                return not any((d.action,d.target,d.value)==(c.action,c.target,c.value)
                               for c in self.choices(page,self.job.task,self.job.interactive))
        # Auxiliary actions retain their normal contract and cannot satisfy a tracked step.
        if d.action not in ("fill","type","clear","click","double","verify","scroll","extract","screenshot"):
            return False
        if d.action!=step["action"] and not (step["action"]=="fill" and d.action=="type"):
            return True
        value=step["value"]
        item=control(page,d.target)
        if self.field_action():
            if not d.target or not self.target_matches(item):
                return True
            if d.action=="type":
                return item.get("value","")+d.value!=value
            return d.value!=value
        if d.action=="verify":
            if step.get("scope") in ("heading","absent","navigation","extraction"):
                return d.value!=self.verify_marker(step)
            return bool(d.target) or value not in d.value
        if d.action in ("scroll","extract"):
            return bool(value and d.value!=value)
        return False

    @property
    def active(self):
        return self.steps[self.cursor] if self.cursor<len(self.steps) else None

    @staticmethod
    def transition(step,status):
        step["status"]=status
        step["transitions"].append(status)

    def pending(self):
        return [f'{s["id"]}. {s["instruction"]}' for s in self.steps[self.cursor:]]

    def links(self,page):
        if not self.active or self.active["action"]!="navigate":
            return {}
        label=self.active["value"]
        found={item["href"]:item for item in page["elements"] if read_link(item)
                and (clean(item.get("label",""))==clean(label) or item["href"]==label)
                and item["href"]!=page["url"]}
        if not found and label and binding.pagination(self.active,page):
            for item in binding.pagination(self.active,page):
                found[item["href"]]=item
        return found

    def choices(self,page,task,interactive):
        step=self.active
        if not step:
            return []
        if not self.sequence and step["action"]=="navigate" and page.get("headings") and (
                any(clean(h["label"])==clean(step["value"]) for h in page["headings"]) or not self.links(page)):
            step.update(deferred=True,target=clean(step["value"]))
        if self.deferred():
            return binding.choices(step,page,task,interactive)
        action,value=step["action"],step["value"]
        if self.sequence:
            idx=step["check"]
            kind,expected=self.objectives.checks[idx]
            if step["action"] in ("choose","change") and not resolve_choice(step,page):
                recovery=self.recovery_scroll(page)
                return [recovery] if recovery else []
            if kind in ("verify heading","verify absent","verify navigation","verify extraction"):
                options=[]
                try:
                    d=Decision(action="verify",target="",value=self.verify_marker(step),
                               reason="Verify requested page state")
                    d.validate_page(page,task,interactive)
                    options=[d]
                except ValueError:
                    options=[]
            elif kind in METHODS or (self.advanced and kind in ("click","double")):
                options=bound_choice(step,page,task,interactive,self.submission)
            else:
                options=alternatives(self.objectives,[(idx,kind,expected)],page,interactive)
            if self.field_action() and kind!="new":
                options=[d for d in options if self.target_matches(control(page,d.target))]
            if not options and self.field_action() and not self.guard():
                scroll=self.recovery_scroll(page)
                if scroll and (step["id"],page["url"],page.get("scroll")) not in self.recoveries:
                    return [scroll]
            return options
        if action=="navigate":
            options=[("click",item["id"],"") for item in self.links(page).values()]
            if not options and page.get("scroll",0)>0:
                options=[("scroll","","top")]
            if not options and value in (task.url,*task.sites) and read_link(dict(tag="a",href=value)):
                options=[("open","",value)]
        elif self.source and page["url"]!=self.source:
            return []
        elif action in ("extract","screenshot") or (action=="scroll" and value):
            options=[(action,"",value or ("text" if action=="extract" else ""))]
        else:
            return []
        choices=[]
        for kind,target,arg in options:
            try:
                d=Decision(action=kind,target=target,value=arg,reason="Current page objective")
                d.validate_page(page,task,interactive)
                choices.append(d)
            except ValueError:
                continue
        return choices

    @staticmethod
    def destination(d,page):
        if d.action in ("open","new"):
            return d.value
        if d.action=="click":
            return next((e.get("href") for e in page["elements"] if e["id"]==d.target),None)

    def conflict(self,d,page):
        step=self.active
        if not step:
            if self.guards:
                return d.action not in ("finish","blocked","inspect","vision","verify","extract","wait")
            return self.sequence and d.action in ("fill","clear","type","click","double")
        if self.guard() and d.action not in ("finish","blocked"):
            return not any((d.action,d.target,d.value)==(choice.action,choice.target,choice.value)
                           for choice in self.choices(page,self.job.task,self.job.interactive))
        if self.sequence or self.deferred():
            return self.sequence_conflict(d,page)
        url=self.destination(d,page)
        if url:
            if step["action"]!="navigate":
                if self.source and url==self.source and url!=page["url"]:
                    return False
                # A later destination cannot consume the current page's work.
                labels={clean(e["label"]) for e in page["elements"] if e.get("href")==url}
                if any(s["action"]=="navigate" and (s["value"]==url or clean(s["value"]) in labels)
                       for s in self.steps[self.cursor+1:]):
                    return True
            if step["action"]=="navigate" and (url in self.links(page) or url==step["value"]):
                return False
            return bool(self.links(page)) or url==page["url"] or any(
                s.get("url")==url for s in self.steps[:self.cursor])
        if d.action in ("extract","screenshot"):
            if step["action"]!=d.action or self.source and page["url"]!=self.source:
                return True
            return bool(step["value"] and step["value"]!=d.value)
        return False

    def record(self,d,before,after,fact):
        step=self.active
        if not step or fact["outcome"]!="verified":
            return
        url=after["url"]
        if self.deferred():
            if fact.get("proof",{}).get("objective_id")!=step["id"]:
                return
            step.update(method=d.action,destination=fact["proof"]["destination"],
                        semantic_binding=fact["proof"]["semantic_binding"])
            self.job.read_heading=step["destination"] if d.action in ("scroll","verify") else None
        elif self.sequence:
            if d.action=="scroll" and self.field_action():
                self.recoveries.add((step["id"],before["url"],before.get("scroll")))
                return
            if self.sequence_conflict(d,before) or d.action not in (step["action"],"type"):
                return
            if d.action=="compare" and not supports_expectation(fact["result"],step["value"]):
                return
            if d.action in ("click","key","double"):
                self.submission=fact["result"].get("submission") if isinstance(fact["result"],dict) else None
                if (self.submission and not self.submission.get("mismatched_fields")
                        and self.submission.get("marker")
                        and (self.submission.get("verified") or self.submission.get("submitted"))):
                    expected=requested_fields(self.job.data["actions"][:-1],url)
                    submitted=dict(self.submission["fields"])
                    if any(v["value"] is not None and submitted.get(k)!=v["value"]
                           for k,v in expected.items()):
                        self.submission=None
                else:
                    self.submission=None
            if self.field_action():
                step.update(target_id=d.target,target_name=fact["name"])
                if d.action in ("fill","clear","verify") and fact["result"][1]!=step["value"]:
                    return
            if d.action=="scroll":
                edge=step["value"]
                pos=fact["result"]
                if edge in ("top","bottom") and pos["boundary"] not in (edge,"both"):
                    return
                if edge in ("up","down") and (pos["after"]-pos["before"])*(1 if edge=="down" else -1)<=0:
                    return
        elif step["action"]=="navigate":
            dest=self.destination(d,before)
            if not dest or (dest not in self.links(before) and dest!=step["value"]):
                return
            if url==before["url"] or url!=fact["url"]:
                return
            self.source=url
        else:
            if d.action!=step["action"] or before["url"]!=url or (self.source and self.source!=url):
                return
            if d.action=="scroll" and step["value"] and fact["result"]["boundary"] not in (step["value"],"both"):
                return
            if d.action=="extract" and not str(fact["result"]).strip():
                return
        if not self.deferred() and d.action in ("click","open","new","close","tab","back","forward","reload"):
            self.job.read_heading=None
        self.source=url
        step.update(url=url,evidence_id=fact["id"])
        self.transition(step,"verified")
        if (rule:=self.guard()) and rule[1]:
            self.locked_branches.add(rule[1][0])
        self.cursor+=1
        if self.active:
            if self.sequence and self.active["action"]=="key" and d.action in ("fill","clear","type"):
                if not self.active["target"] or self.active["target"] in clean(fact["name"]):
                    self.active["target"]=clean(fact["name"])
                    self.active["key_field"]=True
            self.transition(self.active,"active")

    def review_data(self,records):
        if not self.steps:
            return records
        # Keep source observations in the ledger, send full extraction results only once.
        for action in records["actions"]:
            if action["action"] in ("click","open","new"):
                for side in ("before","after"):
                    action.pop(side,None)
        ids={e["id"]:e["index"] for e in records["evidence"]}
        records["objectives"]=[dict(id=s["id"],instruction=s["instruction"],url=s["url"],citation=ids[s["evidence_id"]])
                               for s in self.steps if s.get("evidence_id") in ids]
        return records

    def covered(self,citations,evidence):
        cited={evidence[i-1]["id"] for i in citations if 1<=i<=len(evidence)}
        self.uncited={s["id"] for s in self.steps if s["status"]!="skipped" and (s["action"] in ("extract","verify") or s.get("semantic_binding"))
                      and s.get("evidence_id") not in cited}
        return not self.active and not self.uncited

    def finish(self,success):
        for step in self.steps:
            if success and step["status"]=="verified":
                self.transition(step,"completed")
            elif not success and (step["status"]=="active" or step["id"] in self.uncited):
                self.transition(step,"failed")
