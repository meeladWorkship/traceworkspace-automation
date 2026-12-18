"""One typed contract for Ollama output and executor inputs."""
import re
from typing import Annotated, Literal, Union, get_args
from urllib.parse import urlsplit, unquote_plus
from pydantic import BaseModel, ConfigDict, Field, RootModel, create_model, model_validator

def origin(url):
    u = urlsplit(url)
    if u.scheme not in ("http","https") or not u.hostname or u.username is not None or re.search(r'[\\\s\x00-\x1f]',url) or u.port == 0:
        raise ValueError("Use an HTTP(S) URL without credentials")
    return u.scheme, u.hostname, u.port or (443 if u.scheme=="https" else 80)

def supplied_urls(task):
    """Only explicit same-origin URLs in user instructions extend the approved start URLs."""
    allowed = {task.url, *task.sites}
    origins = {origin(url) for url in allowed}
    for key, value in task.model_extra.items():
        if key.lower() not in {"task", "tasks", "instruction", "instructions", "goal", "objectives", "objective", "prompt"}:
            continue
        for text in value if isinstance(value, list) else [value]:
            if not isinstance(text, str):
                continue
            for match in re.findall(r"https?://[^\s<>\"']+", text):
                url = match.rstrip(".,;!)")
                try:
                    if origin(url) in origins:
                        allowed.add(url)
                except ValueError:
                    pass
    return allowed


# Plain anchors can be followed by a direct GET without dispatching page handlers.
SENSITIVE = re.compile(
    r"\b(?:log[\s_-]*out|sign[\s_-]*out|sign[\s_-]*in|login|logout|register|"
    r"delete|destroy|remove|revoke|unsubscribe|cancel|subscribe|confirm|approve|"
    r"activate|deactivate|reset|password|token|secret|oauth|authorize|checkout|"
    r"pay|payment|purchase|buy|order|cart|submit|send|transfer|publish|save|"
    r"update|edit|create|add|accept|reject|action|method|execute|install|disconnect|deleteaccount)\b", re.I)


def read_link(item):
    href=item.get("href","")
    if item.get("tag")!="a" or item.get("role") not in ("a","link",None):
        return False
    if any(item.get(k) for k in ("disabled","private","download","handler","truncated")):
        return False
    try:
        if origin(href)[2] in (8000,11435):
            return False
    except ValueError:
        return False
    url=urlsplit(href)
    if re.search(r"\.(?:exe|msi|dmg|pkg|deb|rpm|apk|zip|tar|gz|xz|bz2|7z|iso)$",unquote_plus(url.path),re.I):
        return False
    text=unquote_plus(unquote_plus(" ".join((url.path,url.query,url.fragment,item.get("label","")))))
    return not SENSITIVE.search(text.replace("_"," "))


Empty = Literal[""]
Target = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,11}$")]
Text = Annotated[str, Field(min_length=1, max_length=1500)]
Visible = Annotated[str, Field(min_length=1, max_length=1500)]
Key = Literal["Enter","Escape","Tab","ArrowUp","ArrowDown","ArrowLeft","ArrowRight","Space","Home","End","Backspace"]
Scroll = Union[Literal["top","bottom","up","down"], Annotated[int,Field(ge=-1000000,le=1000000)]]
Artifact = Literal["verify","extract","screenshot","scroll"]

class Action(BaseModel):
    model_config = ConfigDict(extra="forbid",strict=True,frozen=True)
    reason: str = Field(max_length=240)
    required: list[Artifact] = Field(default_factory=list,max_length=4)

    @model_validator(mode="after")
    def semantic_checks(self):
        if self.action in ("new","open"):
            origin(self.value)
        if self.action=="wait":
            if self.target and self.value not in ("visible","hidden","enabled","disabled","stable"):
                raise ValueError("Element waits require visible, hidden, enabled, disabled or stable")
            if isinstance(self.value,str):
                if not self.value.removeprefix("text:").strip():
                    raise ValueError("Provide wait text")
                if self.value.startswith("condition:") and self.value[10:] not in ("load","domcontentloaded","networkidle","content"):
                    raise ValueError("Unknown page condition")
        if self.action=="verify" and not self.target and not self.value.strip():
            raise ValueError("Provide nonempty visible text")
        if self.action=="select" and not self.value.strip():
            raise ValueError("Provide a nonempty option label")
        if self.action=="scroll" and self.value==0:
            raise ValueError("Use a nonzero distance or top/bottom/up/down")
        return self

# All unused arguments must be empty. Never infer arguments from prose.
GROUPS = [
    ("inspect close back forward reload screenshot vision finish blocked",Empty,Empty),
    ("click double clear check uncheck",Target,Empty),
    ("type fill select",Target,Text),
    ("key",Target,Key),
    ("open new",Empty,Annotated[str,Field(min_length=8,max_length=4096)]),
    ("scroll",Empty,Scroll),
    ("tab",Empty,Annotated[int,Field(ge=0,le=5)]),
    ("wait",Union[Empty,Target],Union[Visible,Annotated[int,Field(ge=1,le=10000)]]),
    ("verify",Union[Empty,Target],Annotated[str,Field(max_length=1500)]),
    ("extract",Empty,Literal["text","links","tables"]),
    ("compare",Empty,Literal["any","match","changed"]),
]
variants = tuple(create_model(names.split()[0].title()+"Action",__base__=Action,
    action=(Literal[tuple(names.split())],...),target=(target,...),value=(value,...))
    for names,target,value in GROUPS)
Actions = Annotated[Union[variants], Field(discriminator="action")]

class Decision(RootModel[Actions]):
    @model_validator(mode="before")
    @classmethod
    def normalize(cls,data):
        if not isinstance(data,dict):
            return data
        data=dict(data)
        action=data.get("action")
        value=data.get("value")
        if action=="wait" and isinstance(value,str):
            value=value.strip()
            if re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?(?:ms)?",value):
                digits=value.removesuffix("ms")
                if not digits.isdecimal() or len(digits)>5:
                    raise ValueError("Wait duration must be 1–10000 integer milliseconds")
                value=int(digits)
            data["value"]=value
        if type(data.get("target")) is int:
            data["target"]=str(data["target"])
        if isinstance(value,str) and action in ("scroll","tab","key","extract","open","new"):
            value=value.strip()
            if action=="key":
                value=next((k for k in get_args(Key) if k.lower()==value.lower()),value)
            if action in ("scroll","extract"):
                value=value.lower()
            if action in ("scroll","tab") and re.fullmatch(r"[+-]?[0-9]{1,7}",value):
                value=int(value)
            data["value"]=value
        return data

    @classmethod
    def model_json_schema(cls,**kwargs):
        # Inline disjoint variants for inference engines without discriminator support.
        return {"anyOf":[variant.model_json_schema(**kwargs) for variant in variants]}

    @property
    def action(self):return self.root.action
    @property
    def value(self):return self.root.value
    @property
    def target(self):return self.root.target
    @property
    def reason(self):return self.root.reason

    def validate_page(self,state,task,interactive):
        if self.target:
            item=next((e for e in state["elements"] if e["id"]==self.target),None)
            if not item or item.get("private"):
                raise ValueError("Missing or protected target. Choose a current element ID")
            navigation=self.action=="click" and read_link(item)
            if not navigation and self.action not in ("verify","wait") and (not interactive or origin(state["url"]) not in
                    {origin(u) for u in [task.url,*task.sites]}):
                raise ValueError("Interaction requires explicit authorization for this origin")
            if item.get("disabled") and self.action not in ("wait","verify"):
                raise ValueError("Control disabled. Wait for enabled state.")
            if self.action=="uncheck" and item.get("role")=="radio":
                raise ValueError("Choose another radio option using check")
            if self.action in ("type","fill","clear") and item.get("role") in ("radio","checkbox","button","submit","file","hidden","reset"):
                raise ValueError("Choose an editable field")
            if self.action in ("check","uncheck") and item.get("tag") and "checked" not in item:
                raise ValueError("Choose a checkbox or radio input")
            if self.action=="select" and item.get("tag") and item["tag"]!="select":
                raise ValueError("Choose a native select element")
            if self.action in ("type","fill","clear","verify") and item.get("tag") and item["tag"] not in (
                    ("input","textarea","select") if self.action=="verify" else ("input","textarea")):
                raise ValueError("Choose an input or textarea, or verify visible text without a target")
            if self.action=="select" and "options" in item and self.value not in item["options"]:
                raise ValueError("Select an observed option label")
        if self.action in ("new","open") and self.value not in supplied_urls(task).union(state.get("links",[])):
            raise ValueError("Choose a supplied URL or observed link")
        if self.action=="tab" and self.value>=len(state["tabs"]):
            raise ValueError("Choose an existing zero-based tab index")
        if self.action=="close" and len(state["tabs"])<2:
            raise ValueError("Keep one tab open")
        if self.action=="new" and len(state["tabs"])>=6:
            raise ValueError("Tab limit reached")
