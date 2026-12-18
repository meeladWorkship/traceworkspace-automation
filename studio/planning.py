"""Ground explicit outstanding objectives in the current page, without guessing targets."""
from .contract import Decision
from .ledger import clean


def alternatives(objectives, outstanding, page, interactive):
    choices=[]
    for index,action,value in outstanding:
        target=""
        argument,label=objectives.arguments.get(index,(value,""))
        if action in ("fill","clear","verify input","click","double"):
            controls=[]
            for item in page["elements"]:
                if item.get("private") or item.get("disabled"):
                    continue
                name=clean(item.get("label",""))
                if action in ("fill","clear","verify input"):
                    roles = ("text","search","email","tel","url","number","textarea","textbox","searchbox")
                    if action == "verify input":
                        roles += ("checkbox", "radio", "combobox")
                    if item.get("tag") not in ("input","textarea","select") or item.get("role") not in roles:
                        continue
                    if label and label not in name:
                        continue
                elif not value or name!=value or not (
                        item.get("tag")=="button" or item.get("role") in ("button","link","submit")):
                    continue
                controls.append(item)
            if len(controls)!=1:
                continue
            target=controls[0]["id"]
            if action=="verify input":
                action="verify"
            elif action!="fill":
                argument=""
        elif action=="verify":
            if not argument or argument not in page["text"]:
                continue
        elif action not in ("extract","screenshot","scroll"):
            continue
        try:
            proposal=Decision(action=action,target=target,value=argument,reason="Explicit objective matched current observation")
            proposal.validate_page(page,objectives.task,interactive)
        except ValueError:
            continue
        choices.append(proposal)
    return choices


def parameters(d):
    return dict(action=d.action,target=d.target,value=d.value)


def same_request(a,b):
    return (a.action,a.target,a.value)==(b.action,b.target,b.value)


def recovery_choice(objectives, outstanding, page, interactive):
    # Only the first explicit, actionable directive is eligible. Never infer a
    # missing field, skip an unresolved prerequisite, or bypass Browser.act.
    if objectives.semantic:
        return None
    for pos, directive in enumerate(outstanding):
        action=directive[1]
        if action.startswith("locate "):
            continue
        if action=="double" or any((a,action) not in (("locate field","fill"),("locate button","click"))
                                    for _,a,_ in outstanding[:pos]):
            return None
        choices=alternatives(objectives,[directive],page,interactive)
        return choices[0] if choices else None
    return None
