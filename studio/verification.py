"""Local proof of browser checks, independent of semantic model citations."""
from .events import submission, rendered_records


def requested_fields(actions, url):
    """Collect verified wire values since the preceding interaction in this form."""
    expected={}
    for fact in reversed(actions):
        if fact["action"] in ("click","key","double") or fact["url"]!=url:
            break
        if fact["outcome"]!="verified":
            continue
        control=fact["before"]["control"]
        name=control.get("name")
        if not name or name in expected:
            continue
        kind=fact["action"]
        if kind in ("fill","type","clear"):
            value=fact["result"][1]
        elif kind=="select":
            value=fact["after"]["control"].get("value")
        elif kind in ("check","uncheck"):
            value=control.get("value") if kind=="check" else None
        else:
            continue
        expected[name]=dict(action_id=fact["id"],action=kind,label=fact["name"],
                            requested=fact["parameters"]["value"],value=value)
    return expected


def form_proof(actions, url, text, marker, tab=None):
    trigger=next((i for i in range(len(actions)-1,-1,-1)
                  if actions[i]["action"] in ("click","key","double")),None)
    if trigger is None:
        raise ValueError("No submission event for this verification")
    fact=actions[trigger]
    if tab is not None and (fact.get("after") or {}).get("tab")!=tab:
        raise ValueError("Submission belongs to a different browser tab")
    event=fact.get("result",{}).get("submission",{})
    submitted_event=event.get("submitted", event.get("verified"))
    if (fact["url"]!=url or fact["outcome"]!="verified" or not submitted_event
            or event.get("marker")!=marker or not marker or marker not in text):
        raise ValueError("Missing verified submission or visible result on the current page")
    expected=requested_fields(actions[:trigger],url)
    fields=event["fields"]
    submitted=dict(fields)
    if not expected or len(submitted)!=len(fields):
        raise ValueError("Missing or ambiguous submitted field bindings")
    for name,check in expected.items():
        if check["action"]=="uncheck":
            matches=name not in submitted
        else:
            matches=check["value"] is not None and submitted.get(name)==check["value"]
        if not matches:
            raise ValueError("Submitted field differs from verified control: "+name)
    output=text[text.rindex(marker):]
    records=list(rendered_records(output))
    if records and any(check["action"]=="uncheck" and key in records[-1][0]
                       for key,check in expected.items()):
        raise ValueError("Unchecked control still present in submitted output")
    result=submission(fields,"",output)
    if result.get("mismatched_fields"):
        raise ValueError("The displayed submitted values differ from the submitted controls")
    return dict(submission_id=fact["id"],expected_fields=expected,submitted=submitted,
                excerpt=output[:2000],confirmed_fields=result.get("verified_fields",[]),
                unverified_fields=result.get("unverified_fields",[]))


def capture(step,decision,before,after,result,text,actions):
    if before["url"]!=after["url"] or before.get("active")!=after.get("active"):
        raise ValueError("Page or active tab changed during verification")
    scope="input" if decision.target else "visible"
    bound=step and step["action"]=="verify" and step.get("scope")
    if bound:
        scope=step["scope"]
    expected=step["value"] if bound and scope!="submission" else decision.value
    proof=dict(scope=scope,expected=expected,url=after["url"],tab=after.get("active"),
               objective_id=step["id"] if step and step["action"]=="verify" else None)
    if scope in ("heading","absent","navigation","extraction"):
        if decision.target or not isinstance(result,str):
            raise ValueError("Structured verification did not observe the requested state")
        if scope=="heading":
            if not isinstance(result,str) or not result.strip() or (
                    str(expected) and result.casefold()!=str(expected).casefold()):
                raise ValueError("Requested heading was not visible")
        elif scope=="absent":
            if result!="confirmed absent: "+str(expected):
                raise ValueError("Requested absence was not confirmed")
        elif scope=="extraction":
            if result != "Previously extracted information remains visible":
                raise ValueError("Previously extracted information was not verified")
        elif not result.startswith("navigation verified: "):
            raise ValueError("Navigation state was not verified")
        proof.update(kind=scope,observed=result)
        return proof
    if scope=="input":
        if not decision.target or not isinstance(result,list) or result[1]!=expected:
            raise ValueError("Expected input value not observed")
        proof.update(control=decision.target,observed=result[1])
    else:
        if decision.target or result!=decision.value or not expected or expected not in result or result not in text:
            raise ValueError("Visible page content did not prove the expected result")
        pos=text.index(result)
        proof["excerpt"]=text[max(0,pos-80):pos+len(result)+80]
        if bound and actions and actions[-1]["action"] in ("click","double","key"):
            source=actions[-1]
            if source["outcome"]=="verified" and source["url"]==after["url"] and source["after"].get("tab")==proof["tab"]:
                proof["interaction_id"]=source["id"]
        if scope=="submission":
            proof.update(form_proof(actions,after["url"],text,result,proof["tab"]))
    return proof


def local_citations(steps,evidence):
    checks={s.get("evidence_id"):s for s in steps if s["action"]=="verify" and s.get("scope")}
    indices=[]
    for i,e in enumerate(evidence,1):
        step=checks.get(e["id"])
        if not step:
            continue
        p=e.get("proof",{})
        if (e["action"]!="verify" or e["outcome"]!="verified" or p.get("action_id")!=e["id"]
                or p.get("objective_id")!=step["id"] or p.get("scope")!=step["scope"]
                or p.get("url")!=step["url"] or e["url"]!=step["url"]):
            continue
        if step["scope"]=="input":
            valid=bool(e["target"]) and p.get("observed")==step["value"]
        elif step["scope"]=="submission":
            valid=bool(p.get("expected_fields") and p.get("submission_id") and p.get("submitted")
                       and p["expected"] in p.get("excerpt",""))
        elif step["scope"] in ("heading","absent","navigation","extraction"):
            valid=not e["target"] and p.get("kind")==step["scope"] and bool(p.get("observed"))
        else:
            valid=not e["target"] and p["expected"]==step["value"] and p["expected"] in p["excerpt"]
        if valid:
            indices.append(i)
    return indices
