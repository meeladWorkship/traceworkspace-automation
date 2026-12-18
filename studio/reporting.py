"""Output processing has no browser or planner access."""
import json
from .review import inconsistency, wire
from .extraction import parse_spec
import re
from copy import deepcopy
from difflib import SequenceMatcher

FIELDS={"task","tasks","instruction","instructions","goal","objectives","objective","prompt"}
OUTPUT=re.compile(
    r"^(?:please |then |and )*(?:(?:provide|give|write|generate|produce|prepare|create|return|deliver|compile|present)"
    r" (?:me )?(?:(?:an?|the|brief|short|detailed|final|structured|concise|json|markdown|written|execution|visual comparison) )*)?"
    r"(report|summari[sz]e|summary|explain|explanation|analy[sz]e|analysis)\b",re.I)
TABLE_OUTPUT = re.compile(r"^(?:present|provide|display|format|organize) (?:the )?(?:extracted )?(?:information|results|data|findings) (?:in|as) (?:a )?(?:structured )?table$", re.I)
def output_request(text):
    return OUTPUT.match(text) or TABLE_OUTPUT.fullmatch(text)

SEPARATOR=re.compile(r"([,;\n]|\.(?=\s|$)|\s+(?:and|then)\s+)",re.I)

WRITE="""Produce the requested output now using the numbered evidence. Do not plan browser actions
or require a pre-existing report. Put the actual answer in summary. Cite evidence indices for
the findings. Set satisfied false if the evidence cannot support the requested answer.
Distinguish interpretation from observations. Never invent facts."""

def findings(evidence):
    """Render only independently checked outcomes, keyed to the report evidence."""
    rows=[]
    for item in evidence:
        kind,value=item["action"],item["result"]
        label=item.get("name","").strip()
        detail=None
        if kind in ("fill","type","select","check","uncheck","clear"):
            detail=f"{label} = {value[1]!r}"
        elif kind=="verify":
            detail=f"Field {label} = {value[1]!r}" if item["target"] else f"Visible text — {value}"
            if item.get("proof",{}).get("scope")=="submission":
                detail+=" — "+json.dumps(item["proof"]["submitted"],ensure_ascii=False)
        elif kind in ("key","click","double") and isinstance(value,dict):
            if value.get("submission",{}).get("verified"):
                detail="Submitted values matched the displayed result — "+value["submission"]["marker"]
            elif value.get("delivered"):
                detail=f"{kind} {item['parameters']['value']} on {label} delivered"
        elif kind=="wait" and isinstance(value,str):
            detail=f"Condition met — {value}"
        elif kind in ("tab","close","new","back","forward"):
            detail=f"{kind} — {item['url']}"
        elif kind=="scroll":
            detail=f"Scroll position {value['after']} px ({value['boundary'] or 'within page'})"
        elif kind=="screenshot":
            detail="Screenshot saved — "+value["image"]
        if detail:
            rows.append(f"[{item['index']}] {detail}")
    return "\n".join(rows)


REPORT_ITEM = re.compile(
    r"^(?:(?:include|list) )?(?:all )?(?:(?:verified|completed|executed|skipped|failed|unresolved|extracted) "
    r"(?:actions|steps|objectives|outcomes|requirements|information|text|links)|failures|source URLs|links)$", re.I
)


def execution_report(data, status):
    evidence = data.get("evidence", [])
    def entry(item):
        result = {key: item[key] for key in ("id","step","action","url","result","error","format") if key in item}
        if structure := data.get("extraction_structure", {}).get(item.get("id")):
            result["structure"] = structure
        return result
    failures = [entry(item) for item in data.get("actions", []) if item["outcome"] == "failed"]
    if data.get("error"):
        failures.append({"error": data["error"]})
    return {
        "execution_summary": {"status": status, "steps": data.get("step", 0)},
        "verified_actions": [entry(item) for item in evidence if item["action"] != "extract"],
        "extracted_information": [entry(item) for item in evidence if item["action"] == "extract"],
        "skipped_actions": [{"instruction": step["instruction"], "reason": step.get("skip_reason")}
                            for step in data.get("objectives", []) if step["status"] == "skipped"],
        "failures": failures,
        "unresolved_requirements": list(dict.fromkeys([*data.get("pending", []),
                                                       *(data.get("verification_pending") or [])])),
    }


class OutputPlan:
    def __init__(self, task, semantic):
        self.outputs=[]
        self.task=task.model_dump()
        report_continuations=set()

        def separate(text):
            if isinstance(text,list):
                return [v for value in text if (v:=separate(value))]
            if not isinstance(text,str):
                return text
            parts=SEPARATOR.split(text)
            if not any(output_request(part.strip()) for part in parts[::2]):
                return text
            kept=[]
            output_index=None
            for i in range(0,len(parts),2):
                clause=parts[i].strip()
                if output_request(clause):
                    self.outputs.append(clause)
                    output_index=len(self.outputs)-1
                elif clause and output_index is not None and parts[i-1].strip().lower() in (",","and") and REPORT_ITEM.fullmatch(clause):
                    self.outputs[output_index]+=parts[i-1]+parts[i]
                    report_continuations.add(clause.casefold())
                elif clause:
                    output_index=None
                    if kept:
                        kept.append(parts[i-1])
                    kept.append(parts[i])
            return "".join(kept).strip()

        for k,v in task.model_extra.items():
            if k.lower() in FIELDS:
                self.task[k]=separate(v)
        # A report continuation is an output requirement, not a
        # separate browser objective.
        for key, field in task.model_extra.items():
            if key.lower() not in FIELDS:
                continue
            for line in field if isinstance(field, list) else [field]:
                if not isinstance(line, str):
                    continue
                for sentence in re.split(r"[;\n]|\.(?=\s|$)", line):
                    if output_request(sentence.strip()):
                        parts = SEPARATOR.split(sentence)
                        for part in parts[2::2]:
                            clause = part.strip().casefold()
                            if re.fullmatch(
                                r"(?:all )?(?:verified|completed|executed) "
                                r"(?:actions|steps|objectives|outcomes)",
                                clause
                            ):
                                report_continuations.add(clause)

        self.semantic = [
            s for s in semantic
            if not output_request(s)
            and s.strip().casefold() not in report_continuations
        ]
        self.compose=any(not TABLE_OUTPUT.fullmatch(s) and (OUTPUT.match(s)[1].lower()!="report" or
                         re.search(r"\breport (?:on|about|comparing|analy[sz]ing)\b",s,re.I))
                         for s in self.outputs)
        if self.outputs and not any(self.task.get(k) for k in self.task if k.lower() in FIELDS):
            self.task["instructions"]="Collect the page content needed for "+", ".join(
                OUTPUT.sub("",s).strip() or "the requested findings" for s in self.outputs)

    def output_gap(self,summary):
        # Negative verdicts stay negative. Missing output is never a browser recovery step.
        return self.outputs and re.search(
            r"\b(?:report|summary|explanation|analysis)\b.{0,60}\b(?:missing|not|absent|lacking)\b"
            r"|\b(?:no|missing|failed to|not|lack of)\b.{0,55}\b(?:report|summary|explanation|analysis)\b",
            summary,re.I)

    def accepts(self,audit,evidence):
        return (audit.satisfied and bool(audit.summary.strip()) and bool(audit.citations)
                and all(1<=i<=len(evidence) and str(evidence[i-1]["result"]).strip()
                        for i in audit.citations)
                and any(evidence[i-1]["action"]!="wait" for i in audit.citations))

    async def generate(self,verified,records,model,schema,structures=None):
        evidence=records["evidence"]
        structures = structures or {}
        extractions = [(row, structures.get(row.get("id"), {})) for row in evidence if row["action"]=="extract"]
        comparisons = [re.search(r"\bcompar(?:e|ing) (?:the )?(?:extracted )?(.+?) (?:from|between|across|on) (?:the |both )?(?:two )?(?:pages|sources)$", instruction, re.I)
                       for instruction in self.outputs]
        comparison_fields = next((parse_spec("extract " + match[1])["fields"] for match in comparisons if match), [])
        records_by_source = [structure.get("records", []) for _, structure in extractions]
        compare = (self.compose and len(extractions)==2 and bool(comparison_fields) and
                   all(rows and all(all(field in record and record[field] for field in comparison_fields)
                                    for record in rows) for rows in records_by_source))
        if self.compose and not compare:
            payload = dict(task=self.task,unresolved=self.outputs,**records)
            answer=await model(WRITE,payload,schema)
            allowed = {row["index"] for row in wire(payload)["evidence"]}
            if inconsistency(answer,allowed) or not self.accepts(answer,evidence):
                raise ValueError("Insufficient cited evidence for the requested output")
            verified=dict(answer.model_dump(),source="semantic",
                          citations=list(dict.fromkeys(verified["citations"]+answer.citations)))
        summary=verified["summary"]
        if self.outputs or any(e["action"]=="extract" for e in evidence):
            sources=[]
            for e in evidence:
                if e["action"]!="extract":
                    continue
                i=e["index"]
                if i not in verified["citations"]:
                    verified["citations"].append(i)
                label=f'[{i}] {e["url"]}'
                if label not in sources:
                    sources.append(label)
            if sources:
                if verified["source"]=="execution":
                    extracts=[]
                    for item in evidence:
                        if item["action"] != "extract":
                            continue
                        value=item["result"]
                        structure = structures.get(item.get("id"), {})
                        if structure.get("requested_count") is not None and structure.get("records"):
                            fields = structure.get("requested_fields") or []
                            text = "\n".join(" · ".join(f"{key}: {record[key]}" for key in fields if key in record)
                                             for record in structure["records"])
                        elif item.get("format")=="links" and isinstance(value,list) and all(
                                isinstance(link,(list,tuple)) and len(link)==2 for link in value):
                            text="\n".join(f"- {label or 'Link'} | {url}" for label,url in value)
                        else:
                            text=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False,indent=2)
                        extracts.append(text)
                    summary+="\n\nExtracted information\n"+"\n\n".join(extracts)
                summary+="\n"+"\n".join(sources)
        if any(TABLE_OUTPUT.fullmatch(instruction) for instruction in self.outputs):
            tables = []
            for row, structure in extractions:
                entries = structure.get("records") or []
                fields = structure.get("requested_fields") or []
                if not entries or not fields:
                    continue
                table = ["Source: " + row["url"], "| " + " | ".join(fields) + " |",
                         "| " + " | ".join("---" for _ in fields) + " |"]
                for record in entries:
                    table.append("| " + " | ".join(str(record.get(field, "")).replace("|", r"\|").replace("\n", " ")
                                                        for field in fields) + " |")
                tables.append("\n".join(table))
            if not tables:
                raise ValueError("No structured records support the requested output table")
            summary += "\n\nStructured information\n" + "\n\n".join(tables)
        if compare:
            summary += "\n\nExtracted field comparison"
            for field in comparison_fields:
                left,right = [[str(record[field]) for record in rows] for rows in records_by_source]
                summary += "\n" + field.capitalize()
                for label, values in (("Both sources", [value for value in left if value in right]),
                                      ("First source only", [value for value in left if value not in right]),
                                      ("Second source only", [value for value in right if value not in left])):
                    summary += "\n" + label + ": " + (", ".join(values) or "None")
        if self.outputs and any(e["action"] in ("key","select","check","uncheck","tab","double") for e in evidence):
            summary+="\n\nVerified outcomes\n"+findings(evidence)
        return dict(verified,summary=summary)


def compact_context(data):
    """Remove only redundant wire data. Retain full observations and evidence on disk."""
    if "page" in data:
        page=data["page"]
        hrefs={e.get("href") for e in page["elements"]}
        if page.get("links") and all(link in hrefs for link in page["links"]):
            return dict(data,page={k:v for k,v in page.items() if k!="links"})
    if "actions" not in data:
        return data
    texts={e["url"]:e for e in data["evidence"]
           if e["action"]=="extract" and isinstance(e["result"],str)}
    if not texts:
        return data
    actions=deepcopy(data["actions"])
    for action in actions:
        for side in ("before","after"):
            obs=action.get(side)
            if not obs or obs["url"] not in texts or len(obs["text"])<500:
                continue
            ref=texts[obs["url"]]
            lines=obs["text"].splitlines(keepends=True)
            source=ref["result"].splitlines(keepends=True)
            for i,j,count in reversed(SequenceMatcher(None,lines,source).get_matching_blocks()):
                if len("".join(lines[i:i+count]))>250:
                    lines[i:i+count]=[f'[same as evidence {ref["index"]}, lines {j+1}-{j+count}]\n']
            obs["text"]="".join(lines)
    return dict(data,actions=actions)
