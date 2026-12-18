"""Observe input delivery and native submissions independently of planner statements."""
import json
import re
from playwright.async_api import TimeoutError as PlaywrightTimeout

ARM = """(el, spec) => {
 window.__traceAbort?.abort();
 const controller=window.__traceAbort=new AbortController();
 const form=el.form;
 const token={fired:false, submitted:false, fields:[], fieldTypes:Object.create(null)};
 window.__traceEvent=token;
 const event=spec.kind==='key'?'keydown':spec.kind==='double'?'dblclick':'click';
 el.addEventListener(event,e=>{
   token.fired=e.isTrusted && (event!=='keydown'||e.key===spec.key||e.code===spec.key);
 },{capture:true,once:true,signal:controller.signal});
 if(form)form.addEventListener('submit',()=>{
    token.submitted=true;
    for(const field of form.elements){
     if(!field.name || field.disabled || ['hidden','password','file','button','submit','reset'].includes(field.type)
        || (/token|secret|password|card|ssn/i.test(field.name))
        || (['checkbox','radio'].includes(field.type)&&!field.checked))continue;
     if(field.value) {token.fields.push([field.name,field.value]); token.fieldTypes[field.name]=field.type;}
    }
 },{capture:true,once:true,signal:controller.signal});
 return {text:document.body.innerText,form:!!form,submit:!!form && el.type==='submit'};
}"""

def rendered_records(text):
    """Find complete rendered JSON records, including unchanged fields in updates."""
    decoder=json.JSONDecoder()
    offset=0
    while (start:=text.find("{",offset))>=0:
        try:
            value,offset=decoder.raw_decode(text,start)
        except ValueError:
            offset=start+1
            continue
        if isinstance(value,dict):
            lines=text[:start].strip().splitlines()
            yield value,lines[-1].strip()[:500] if lines else text[start:offset].splitlines()[0][:500]


def submission(fields,before,after,field_types=None):
    """Confirm each submitted field independently of the submission event.

    A confirmation can omit an undisplayed control (for example an unchecked or
    unchecked-looking checkbox). Those fields are reported as unverified, while
    a field whose displayed value differs is a mismatch.
    """
    field_types = field_types or {}
    old=[record for record,_ in rendered_records(before)]
    candidates=[(record,marker) for record,marker in rendered_records(after) if record not in old]
    candidates=[(record,marker) for record,marker in candidates
                if any(key in record for key,_ in fields)]
    values=[]
    marker=""
    if candidates:
        def score(candidate):
            record=candidate[0]
            return sum(1 for key,value in fields if key in record and str(record[key])==value)
        record,marker=max(candidates,key=score)
        for key,value in fields:
            if key not in record:
                values.append(dict(name=key,value=value,status="unverified",verified=False))
            elif str(record[key])==value:
                values.append(dict(name=key,value=value,status="confirmed",verified=True))
            else:
                values.append(dict(name=key,value=value,status="mismatch",verified=False))
    else:
        prior=set(before.splitlines())
        added=[line.strip() for line in after.splitlines() if line.strip() and line not in prior]
        output="\n".join(added)
        marker=added[0][:500] if added else ""
        for key,value in fields:
            # Generic checkbox tokens (such as "on") aren't proof unless
            # the visible confirmation explicitly associates them with the field.
            pattern = (r"(?<!\w)" + re.escape(key) + r"\s*[:=]\s*" + re.escape(value) + r"(?!\w)"
                       if field_types.get(key) == "checkbox" else r"(?<!\w)" + re.escape(value) + r"(?!\w)")
            confirmed=bool(added) and bool(re.search(pattern,output))
            values.append(dict(name=key,value=value,status="confirmed" if confirmed else "unverified",
                               verified=confirmed))
    verified_fields=[item["name"] for item in values if item["verified"]]
    unverified_fields=[item["name"] for item in values if item["status"]=="unverified"]
    mismatched_fields=[item["name"] for item in values if item["status"]=="mismatch"]
    return dict(verified=bool(fields and not mismatched_fields and len(verified_fields)==len(fields)),
                submitted=True,fields=fields,marker=marker,values=values,
                verified_fields=verified_fields,unverified_fields=unverified_fields,
                mismatched_fields=mismatched_fields)


async def dispatch(page,element,action,value):
    # ElementHandle.evaluate runs against the exact element that was approved.
    probe=await element.evaluate(ARM,dict(kind=action,key=value)) if hasattr(element,"evaluate") else None
    old_url=page.url
    if action=="key":
        await element.press(value)
    else:
        await (element.click() if action=="click" else element.dblclick())
    if not isinstance(probe,dict):
        return None
    if page.url!=old_url:
        return dict(event=action,destination=page.url)
    event=await page.evaluate("()=>window.__traceEvent")
    if not event or not event["fired"]:
        raise ValueError("Requested interaction was not delivered to the intended control")
    result=dict(event=action,delivered=True)
    if probe["submit"] and not event["submitted"]:
        raise ValueError("Submit event not observed. Check required fields and validation.")
    if event["submitted"]:
        text=await page.locator("body").inner_text()
        proof=submission(event["fields"],probe["text"],text,event.get("fieldTypes"))
        missing = {name for name in proof["unverified_fields"] if event.get("fieldTypes", {}).get(name) != "checkbox"}
        if missing and not proof["mismatched_fields"] and hasattr(page,"wait_for_function"):
            # Wait for the response, not a fixed delay. Never re-submit the form.
            try:
                await page.wait_for_function("""values=>values.every(v=>document.body.innerText.includes(v))""",
                                             arg=[v for name,v in event["fields"] if name in missing],timeout=4000)
                proof=submission(event["fields"],probe["text"],await page.locator("body").inner_text(),event.get("fieldTypes"))
            except PlaywrightTimeout:
                pass
        result["submission"]=proof
    return result
