import re, asyncio, socket, ipaddress, hashlib
from .extracted_dom import collect_structure
from .extraction import apply_spec, validate as validate_extraction
from .visual import private_screenshot
from .events import dispatch
from .workflow import ConditionChanged
from .visual import compare_pngs, supports_expectation
from .contract import origin, read_link, supplied_urls

DOM=r"""terms => {
 const ids=window.__qaIds ||= new WeakMap(), elements=[], links=[], outside=[];
 let n=window.__qaCounter||0;
 const headings=[], priority=new Set();
 const normalize=s=>String(s ?? '').toLowerCase().replace(/\s+/g," ").trim();
 const controls=document.querySelectorAll('input,textarea,button,a[href],select,[role],[contenteditable],[tabindex],summary');
 let candidates=controls;
 if(terms){
   const names=new Set(terms.map(normalize));
   for(const h of document.querySelectorAll('h1,h2,h3,h4,h5,h6,[role="heading"]')){
     const rect=h.getBoundingClientRect();
     if(!rect.width||!rect.height||getComputedStyle(h).visibility==='hidden')continue;
     const label=(h.getAttribute("aria-label")||h.innerText).trim().slice(0,150);
     if(!label||headings.length>=60&&!names.has(normalize(label)))continue;
     if(!ids.has(h))ids.set(h,String(++n));
     headings.push({id:ids.get(h),label,y:Math.round(rect.top+scrollY),visible:rect.bottom>0&&rect.top<innerHeight});
   }
   for(const e of controls){
     if(priority.size>=20)break;
     if(names.has(normalize(e.getAttribute('aria-label')||e.textContent||e.title||'')))priority.add(e);
   }
   candidates=new Set([...priority,...controls]);
 }
 for(const e of candidates){
  const r=e.getBoundingClientRect();
  if(!r.width||!r.height||getComputedStyle(e).visibility==='hidden')continue;
  const off=r.bottom<0||r.top>innerHeight;
  if(off && !priority.has(e) && (!e.matches('input,select,textarea,button,a[href]')||outside.length>=40))continue;
  if(!ids.has(e))ids.set(e,String(++n));
  const label=String(e.getAttribute('aria-label')||e.labels?.[0]?.innerText||e.placeholder||e.innerText||e.title||e.name||'');
  const item={id:ids.get(e),tag:e.localName,role:e.getAttribute('role')||e.type||e.localName,label:label.slice(0,100)};
  if(e.localName==='select' && e.labels?.length)
    item.label=e.labels[0].innerText.split('\n')[0].trim().slice(0,100);
  if(terms&&(e.matches("summary")||e.hasAttribute("aria-expanded"))){
    item.menu=true;
    item.expanded=e.matches("summary")?!!e.parentElement.open:e.getAttribute("aria-expanded")==="true";
  }
  if(e.getAttribute('rel'))item.rel=e.getAttribute('rel').slice(0,60);
  if(e.target==='_blank')item.newTab=true;
  if(e.disabled||e.readOnly||e.getAttribute('aria-disabled')==='true')item.disabled=true;
  if(e.name)item.name=e.name;
  if(e.form){
   item.formAction=e.hasAttribute('formaction')?e.formAction:e.form.action;
   item.formMethod=e.hasAttribute('formmethod')?e.formMethod:e.form.method;
  }
  if(e.href && typeof e.href==='string'){
   if(e.href.length>4096 || label.length>100)item.truncated=true;
   item.href=e.href.slice(0,4096);

   if(e.hasAttribute('download'))item.download=true;
   if(e.onclick||e.hasAttribute('onclick')||e.hasAttribute('data-method')||e.hasAttribute('data-turbo-method'))item.handler=true;
  }
  if(e.type==='password'||e.type==='file')item.private=true;
  else if('value' in e && e.value != null)item.value=String(e.value).slice(0,120);
  if(['checkbox','radio'].includes(e.type))item.checked=e.checked;
  if(e.options){
   const options=Array.from(e.options).slice(0,30);
   item.options=options.map(o=>o.label.slice(0,60));
   if(terms){
    item.enabledOptions=options.filter(o=>!o.matches(':disabled')).map(o=>o.label.slice(0,60));
    if(e.options.length>30 || options.some(o=>o.label.length>60))item.optionsTruncated=true;
   }
  }
  if(off){item.offscreen=true;(priority.has(e)?elements:outside).push(item)}else elements.push(item);
  if(elements.length>=55)break;
 }
 elements.push(...outside.slice(0,Math.min(16,55-elements.length)));
 for(const item of elements)if(item.href&&!item.truncated)links.push(item.href);
 window.__qaCounter=n;
 return {...(terms?{headings}:{}),url:location.href,title:document.title.slice(0,120),scroll:scrollY,scrollMax:document.scrollingElement.scrollHeight-document.scrollingElement.clientHeight,elements,links,
 text:scrollY ? Array.from(document.querySelectorAll('h1,h2,h3,h4,p,pre,li,td,div,span,label,button')).filter(e=>{
 const b=e.getBoundingClientRect();return b.bottom>0&&b.top<innerHeight&&b.height<=innerHeight&&e.innerText&&(!e.childElementCount||e.matches('p,li,h1,h2,h3'))
 }).slice(0,90).map(e=>e.innerText.slice(0,350)).join(' ').slice(0,3500):document.body.innerText.slice(0,3500),
 challenge:!!document.querySelector('iframe[src*="captcha"],iframe[src*="challenges.cloudflare"]')||
 /verify (you are|you're) human|checking your browser|complete the captcha/i.test(document.body.innerText)}
}"""
SECTION=r"""id=>{
 const heads=[...document.querySelectorAll('h1,h2,h3,h4,h5,h6,[role="heading"]')];
 const i=heads.findIndex(h=>window.__qaIds?.get(h)===id);
 if(i<0)return "";
 const start=heads[i], level=h=>Number(h.getAttribute("aria-level")||h.tagName.slice(1))||2;
 const end=heads.slice(i+1).find(h=>level(h)<=level(start)&&h.getClientRects().length);
 const range=document.createRange();
 range.setStartBefore(start);
 if(end)range.setEndBefore(end);else range.setEndAfter(document.body);
 const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
 const lines=[];
 let size=0;
 while(walker.nextNode()&&size<5000){
   const node=walker.currentNode;
   if(!range.intersectsNode(node)||!node.data.trim())continue;
   const parent=node.parentElement;
   if(!parent.getClientRects().length||getComputedStyle(parent).visibility==='hidden')continue;
   lines.push(node.data.trim());size+=node.length;
 }
 return lines.join("\n").slice(0,5000)
}"""
READ={"inspect","verify","extract","wait","screenshot","compare","scroll","tab","back","forward","reload","open","new","close"}
TARGET={"click","double","type","fill","clear","select","check","uncheck","key"}

SCROLL = """async value => {
 const root=document.scrollingElement;
 const before=window.scrollY, max=Math.max(0,root.scrollHeight-root.clientHeight);
 const delta=Math.max(1,Math.floor(root.clientHeight*.85));
 const requested=value==='top'?0:value==='bottom'?max:
    before+(value==='up'?-delta:value==='down'?delta:value);
 const goal=Math.min(max,Math.max(0,requested));
 window.scrollTo({top:goal,behavior:'instant'});
 await new Promise(resolve=>requestAnimationFrame(resolve));
 return {before,after:window.scrollY,goal,max};
}"""

def scroll_result(position):
    before,after,goal,maximum=(position[k] for k in ("before","after","goal","max"))
    if abs(after-goal)>1 or (after==before and goal!=before):
        raise ValueError(f"Scroll did not reach {goal}px (actual {after}px)")
    boundary="both" if maximum==0 else "top" if goal==0 else "bottom" if goal==maximum else None
    return dict(position,boundary=boundary,moved=after!=before)

FIXTURE="http://127.0.0.1:8765/"
# Only these reviewed, inert local documents receive reduced prompts. Editing
# a fixture or serving different bytes restores normal approvals.
FIXTURE_DIGESTS={
    FIXTURE:"0b0de375971757fbcc7ec3f64c0fe1169db387712c87f1639f5ac85f28e46d1a",
    FIXTURE+"advanced.html":"212e92beabe2baa519c8b93cc6ccb29de38dfeace585b5f5ebebe28168441d6a",
}
DANGER=re.compile(r"delete|remove|pay(?:ment)?|purchase|order|transfer|password|secret|token|card|ssn|publish|unsubscribe|destroy|revoke|irreversible",re.I)


def resolve_target(item, state):
    """A replacement must have the same semantics and be unambiguous."""
    def identity(control):
        fields=("tag","role","name","label","href","formAction","formMethod","private",
                "newTab","menu","expanded","handler","download","disabled","truncated","value","checked","options","rel")
        return tuple(control.get(k) for k in fields)
    matches=[candidate for candidate in state["elements"] if identity(candidate)==identity(item)]
    same=next((candidate for candidate in matches if candidate["id"]==item["id"]),None)
    if same:
        return same
    if len(matches)==1 and (item.get("label") or item.get("href") or item.get("name")):
        return matches[0]
    raise ValueError("Target changed, disappeared or became ambiguous. Inspect the updated page.")


class Browser:
    def __init__(self,job,context):
        self.job,self.ctx=job,context
        self.urls=supplied_urls(job.task)
        self.allowed={origin(u) for u in self.urls}
        self.public=set()
        self.fixture_page=None
        self.confirmed=False
        self.trusted_pages=set()
        self.visual_captures=[]
        self.last_navigation=None
        self.extraction_spec=None

    async def route(self,route):
        req=route.request
        try:
            site=origin(req.url)
            if site in self.allowed and self.job.interactive:
                return await route.continue_()
            if req.method not in ("GET","HEAD") or site[2] in (8000,11435):
                return await route.abort()
            if site not in self.public:
                addresses=await asyncio.get_running_loop().getaddrinfo(site[1],site[2],type=socket.SOCK_STREAM)
                if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
                    return await route.abort()
                self.public.add(site)
            await route.continue_()
        except (ValueError,OSError):
            await route.abort()

    async def start(self):
        self.ctx.set_default_timeout(4000)
        await self.ctx.route("**/*",self.route)
        await self.ctx.route_web_socket("**/*",lambda ws: ws.close())
        self.page=await self.ctx.new_page()
        self.job.log("Opening "+self.job.task.url)
        await self.goto(self.job.task.url)

    async def goto(self,url):
        response=await self.page.goto(url,wait_until="domcontentloaded",timeout=20000)
        self.fixture_page=None
        if (self.job.interactive and url in FIXTURE_DIGESTS and url in self.urls and response
                and response.url==url and response.status==200
                and hashlib.sha256(await response.body()).hexdigest()==FIXTURE_DIGESTS[url]):
            self.fixture_page=self.page
            self.trusted_pages.add(self.page)
            self.page.once("framenavigated",self.invalidate_fixture)
        if response and response.status>=400 and response.status not in (403,429):
            raise ValueError(f"HTTP {response.status} on {url}")
        if self.last_navigation is None:
            self.last_navigation=dict(action="open",previous=None,url=self.page.url)

    def invalidate_fixture(self,frame):
        self.trusted_pages.discard(frame.page)
        if frame.page is self.fixture_page:
            self.fixture_page=None

    def harmless(self,item,action,value):
        if (not any(self.page is p for p in self.trusted_pages) or self.page.url not in FIXTURE_DIGESTS
                or not self.job.interactive or self.page.url not in self.urls):
            return False
        if (item.get("href") or item.get("private") or item.get("formMethod","get")!="get"
                or item.get("formAction",self.page.url)!=self.page.url
                or DANGER.search(item.get("label","")+" "+item.get("name",""))):
            return False
        return (action in ("check","uncheck","select") or
                (action=="key" and value=="Enter" and item.get("tag")=="input") or
                (action in ("click","double") and item.get("tag")=="button"))


    async def observe(self):
        if self.page.is_closed():
            self.page=self.ctx.pages[-1]
        await self.page.wait_for_load_state("domcontentloaded")
        terms=getattr(self.job,"binding_terms",None)
        state=await self.page.evaluate(DOM,terms) if terms is not None else await self.page.evaluate(DOM)
        state.update(tabs=[p.url[:300] for p in self.ctx.pages],active=self.ctx.pages.index(self.page))
        return state

    async def visible_text(self):
        return await self.page.locator("body").inner_text()

    async def verify_state(self,scope,expected,state):
        p=self.page
        if scope=="heading":
            headings=await p.evaluate("""() => [...document.querySelectorAll('h1,h2,h3,h4,h5,h6,[role="heading"]')]
                .filter(node => {
                    if (node.closest('[data-private],[data-sensitive],[aria-hidden=true],[inert]') || !node.getClientRects().length) return false;
                    return typeof node.checkVisibility === 'function'
                        ? node.checkVisibility({opacityProperty: true, visibilityProperty: true})
                        : getComputedStyle(node).visibility === 'visible';
                }).map(node => (node.getAttribute('aria-label') || node.innerText || '').replace(/\\s+/g,' ').trim())
                .filter(Boolean).slice(0, 80)""")
            if not expected:
                if headings:
                    return headings[0]
                raise ValueError("No visible heading was found")
            match=next((label for label in headings if label.casefold()==str(expected).casefold()),None)
            if match is None:
                raise ValueError("Requested heading was not visible")
            return match
        if scope=="absent":
            role,_,name=str(expected).partition(":")
            if not role or not name:
                raise ValueError("Absence assertion needs an element role and name")
            present=await p.evaluate("""({role, name}) => {
                const norm = value => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                const needle = norm(name);
                const visible = node => {
                    if (!node || node.closest('[data-private],[data-sensitive],[aria-hidden=true],[inert]') || !node.getClientRects().length) return false;
                    return typeof node.checkVisibility === 'function'
                        ? node.checkVisibility({opacityProperty: true, visibilityProperty: true})
                        : getComputedStyle(node).visibility === 'visible';
                };
                const selectors = {
                    button: 'button,[role="button"],input[type="submit"],input[type="button"],input[type="reset"]',
                    link: 'a[href],[role="link"]',
                    heading: 'h1,h2,h3,h4,h5,h6,[role="heading"]',
                    field: 'input,textarea,select,[role="textbox"],[role="combobox"]',
                    input: 'input,textarea,select',
                    checkbox: 'input[type="checkbox"]',
                    dropdown: 'select,[role="combobox"]',
                    option: 'option,[role="option"]',
                    image: 'img,[role="img"]',
                    label: 'label', form: 'form,[role="form"]', table: 'table',
                    list: 'ul,ol,[role="list"]', menu: 'nav,[role="menu"],[role="navigation"]',
                    tab: '[role="tab"],button', element: '*'
                };
                if (role === 'text') return norm(document.body.innerText).includes(needle);
                const selector = selectors[role] || '*';
                const candidates = [...document.querySelectorAll(selector)];
                return candidates.some(node => {
                    if (!visible(node)) return false;
                    if (node.matches('script,style,meta,link,head,html,body')) return false;
                    const values = [node.getAttribute('aria-label'), node.innerText, node.getAttribute('title'),
                        node.getAttribute('placeholder'), node.getAttribute('name')];
                    if ('value' in node && ['INPUT','TEXTAREA','SELECT'].includes(node.tagName)) values.push(node.value);
                    if (node.labels) for (const label of node.labels) values.push(label.innerText);
                    const words = values.map(norm).filter(Boolean);
                    return words.some(value => value === needle) || (role === 'element' && words.some(value => value.includes(needle)));
                });
            }""",{"role":role,"name":name})
            if present:
                raise ValueError(f"Expected {role} {name!r} to be absent, but it is visible")
            return "confirmed absent: "+str(expected)
        if scope=="extraction":
            prior = next((fact for fact in reversed(self.job.data.get("actions", []))
                          if fact["action"] == "extract" and fact["outcome"] == "verified" and
                          fact["url"] == p.url and (fact.get("after") or {}).get("tab") == state.get("active")), None)
            if not prior:
                raise ValueError("No previous extraction from the current page and tab")
            structure = self.job.data.get("extraction_structure", {}).get(prior["id"]) or {}
            records = structure.get("records") or []
            if records:
                current = await collect_structure(p.locator("body"))
                fields = structure.get("requested_fields") or ["name","price","availability","author","quote","tags"]
                expected_rows = [{key: record[key] for key in fields if key in record} for record in records]
                if (not all(expected_rows) or not current or not all(
                        any(all(record.get(key)==value for key,value in expected_row.items())
                            for record in current.get("records", [])) for expected_row in expected_rows)):
                    raise ValueError("Previously extracted records no longer match visible page content")
            else:
                value = prior.get("result")
                if not isinstance(value, str) or not value.strip() or " ".join(value.split()) not in " ".join((await self.visible_text()).split()):
                    raise ValueError("Previously extracted text no longer matches visible page content")
            return "Previously extracted information remains visible"
        if scope=="navigation":
            nav=getattr(self,"last_navigation",None)
            if not isinstance(nav,dict) or nav.get("url")!=p.url or not p.url.startswith(("http://","https://")):
                raise ValueError("Navigation state was not verified")
            return "navigation verified: "+p.url
        raise ValueError("Unsupported verification scope")

    async def capture(self,label):
        try:
            explicit=getattr(self.job,"visual_comparison",False) and label.endswith(" · screenshot")
            if explicit:
                data=await private_screenshot(self.page, type="png",animations="disabled",caret="hide",scale="css",timeout=3500)
            else:
                data=await private_screenshot(self.page, type="jpeg",quality=62,timeout=3500)
            self.job.save_image(label,data)
            if explicit:
                self.visual_captures=[*self.visual_captures[-1:],(self.job.data["images"][-1][0],data)]
            return data
        except Exception as exc:
            self.job.log("Screenshot unavailable · "+str(exc)[:120])

    async def refresh(self,state,item):
        fresh=await self.observe()
        if (fresh["url"]!=state["url"] or fresh.get("active")!=state.get("active")
                or fresh.get("challenge")):
            raise ValueError("Source page changed. Inspect the new page before continuing.")
        condition=getattr(self,"condition_check",None)
        if condition and not condition(fresh):
            raise ConditionChanged("Condition changed before the click")
        return resolve_target(item,fresh)

    async def handle(self,item):
        handle=await self.page.evaluate_handle(
            "id=>Array.from(document.querySelectorAll('*')).find(e=>window.__qaIds?.get(e)===id)",
            item["id"])
        return handle.as_element()

    async def confirm(self,message):
        await self.job.pause(message)
        self.confirmed=True

    async def follow(self,d,state,item):
        href=item["href"]
        site=origin(href)
        if site[2] in (8000,11435) or item.get("truncated") or item.get("disabled"):
            raise ValueError("Reserved, disabled or incomplete link")
        current=await self.refresh(state,item)
        if not read_link(current):
            if (not self.job.interactive or site not in self.allowed
                    or origin(state["url"]) not in self.allowed):
                raise ValueError("Sensitive destination requires explicit authorization")
            await self.confirm(f"Approve navigation to {href} from {state['url']}?")
            await self.refresh(state,current)
        if d.action=="new" or (d.action=="click" and current.get("newTab")):
            if len(self.ctx.pages)>=6:
                raise ValueError("Tab limit reached")
            self.page=await self.ctx.new_page()
        await self.goto(href)
        final=self.page.url
        if final==state["url"] and href!=final and d.action!="new":
            raise ValueError("Navigation returned to the source page. Check the destination.")
        origin(final)
        result={"navigation":"GET","requested":href,"final":final}
        self.last_navigation=dict(action=d.action,previous=state["url"],url=final)
        return result

    async def act(self,d,state):
        self.confirmed=False
        a,v=d.action,d.value
        self.verification_text=None
        p=self.page
        if p.url!=state["url"]:
            raise ValueError("Page moved. Refresh references.")
        if a=="compare":
            if len(self.visual_captures)!=2:
                raise ValueError("Comparison requires two saved explicit screenshots")
            (before_id,before),(after_id,after)=self.visual_captures
            ratio=await compare_pngs(self.ctx,before,after)
            outcome="changed" if ratio else "match"
            result=dict(outcome=outcome,changed_pixel_ratio=ratio,expected=v,images=[before_id,after_id])
            return dict(result,matches_expectation=supports_expectation(result,v))
        if a=="verify" and isinstance(v,str) and v.startswith("@verify:"):
            scope,_,expected=v[len("@verify:"):].partition(":")
            return await self.verify_state(scope,expected,state)
        item=next((e for e in state["elements"] if e["id"]==d.target),None)
        if a=="click" and item and read_link(item):
            return await self.follow(d,state,item)
        if a not in READ and (not self.job.interactive or origin(p.url) not in self.allowed):
            raise ValueError("Interaction requires explicit authorization for this origin")
        if a in TARGET or (a in ("verify","wait") and d.target):
            if not item or item.get("private"):
                raise ValueError("Missing or protected target")
            if a!="wait":
                item=await self.refresh(state,item)
            e=await self.handle(item)
            if a=="wait":
                if e:
                    await e.wait_for_element_state(v)
                elif v!="hidden":
                    raise ValueError("Stale element")
                return {"element":d.target,"state":v}
            if not e or not await e.is_visible():
                item=await self.refresh(state,item)
                e=await self.handle(item)
                if not e or not await e.is_visible():
                    raise ValueError("Stale element")
            if item.get("offscreen"):
                await e.scroll_into_view_if_needed()
            safe_search=(a=="click" and p is self.fixture_page and p.url==FIXTURE
                and item["label"].strip().casefold()=="search"
                and await e.evaluate("el=>el.localName==='button' && !el.form && !el.hasAttribute('formaction')"))
            if not safe_search and not self.harmless(item,a,v) and a!="verify" and (a not in ("fill","type","clear") or
                    re.search("card|payment|security|password|account|token|private|secret|ssn",str(item),re.I)) :
                destination=item.get("href") or item.get("formAction") or ""
                if item.get("href") and (item.get("truncated") or origin(destination) not in self.allowed):
                    raise ValueError("Link destination requires explicit authorization")
                await self.confirm(f"Approve {a} on {item['label']} at {p.url}? Value {v[:120]} Destination {destination}")
                item=await self.refresh(state,item)
                e=await self.handle(item)
                if not e or not await e.is_visible():
                    raise ValueError("Approved target is no longer visible")
            if a=="verify":
                if item.get("role") in ("checkbox", "radio") and v in ("checked", "unchecked"):
                    actual = "checked" if await e.is_checked() else "unchecked"
                else:
                    actual=await e.input_value()
                if actual!=v:
                    raise ValueError("Value mismatch")
                return [item["label"],actual]
            if a in ("type","clear","fill"):
                expected="" if a=="clear" else v
                if a=="type":
                    expected=(await e.input_value())+v
                    await e.press("End")
                    await e.type(v)
                else:
                    await e.fill(expected)
                if await e.input_value()!=expected:
                    raise ValueError("Input did not retain value")
                return [item["label"],expected]
            if a in ("check","uncheck"):
                await e.set_checked(a=="check")
                if await e.is_checked()!=(a=="check"):
                    raise ValueError("Unexpected checked state")
                return [item["label"],a=="check"]
            if a=="select":
                values=await e.select_option(label=v)
                if await e.input_value() not in values or not await e.evaluate("(el,label)=>el.selectedOptions[0]?.label===label",v):
                    raise ValueError("Option mismatch")
                return [item["label"],v]
            prior=list(self.ctx.pages) if self.ctx else []
            if a in ("click","double","key") and any(
                    s["status"]=="pending" and s["value"]=="condition:content"
                    for s in self.job.data.get("objectives",[])):
                self.content_baseline=(p,p.url,await p.locator("body").inner_text())
            result=await dispatch(p,e,a,v)
            opened=[new for new in self.ctx.pages if new not in prior] if self.ctx else []
            if opened:
                self.page=opened[-1]
                await self.page.wait_for_load_state("domcontentloaded")
                origin(self.page.url)
                result=dict(result or {},popup=self.page.url)
            if isinstance(result,dict) and self.page.url!=state["url"]:
                self.last_navigation=dict(action=a,previous=state["url"],url=self.page.url)
            return result
        elif a in ("open","new"):
            if v not in self.urls and v not in state["links"]:
                raise ValueError("Choose an observed link or a supplied URL")
            candidates=[x for x in state["elements"] if x.get("href")==v]
            if candidates:
                link=next((x for x in candidates if not read_link(x)),candidates[0])
                return await self.follow(d,state,link)
            if v not in self.urls:
                raise ValueError("Missing link. Inspect the page again.")
            if not read_link(dict(tag="a",href=v)):
                if not self.job.interactive or origin(state["url"]) not in self.allowed:
                    raise ValueError("Sensitive destination requires explicit authorization")
                await self.confirm(f"Approve navigation to {v}?")
                if p.url!=state["url"]:
                    raise ValueError("Source page changed")
            if a=="new":
                if len(self.ctx.pages)>=6:
                    raise ValueError("Tab limit reached")
                self.page=await self.ctx.new_page()
            await self.goto(v)
            origin(self.page.url)
            self.last_navigation=dict(action="open",previous=state["url"],url=self.page.url)
            return dict(navigation="GET",requested=v,final=self.page.url)
        elif a=="tab":
            tabs=self.ctx.pages
            if [tab.url[:300] for tab in tabs]!=state["tabs"]:
                raise ValueError("Tab list changed. Refresh before switching.")
            self.page=tabs[v]
            await self.page.bring_to_front()
            if self.page.is_closed() or self.ctx.pages.index(self.page)!=v:
                raise ValueError("Tab switch failed")
            return dict(active=v,url=self.page.url)
        elif a=="close":
            if len(self.ctx.pages)==1:
                raise ValueError("Keep one tab open")
            index=self.ctx.pages.index(p)
            await p.close()
            if not p.is_closed() or p in self.ctx.pages:
                raise ValueError("Tab did not close")
            self.page=self.ctx.pages[max(0,index-1)]
            await self.page.bring_to_front()
            return dict(closed=index,active=self.ctx.pages.index(self.page),url=self.page.url)
        elif a in ("back","forward","reload"):
            navigate=p.reload if a=="reload" else getattr(p,"go_"+a)
            response=await navigate(wait_until="domcontentloaded")
            if (not response and p.url==state["url"]) or (response and response.status>=400):
                raise ValueError("History transition unavailable or failed")
            origin(p.url)
            self.last_navigation=dict(action=a,previous=state["url"],url=p.url)
            return dict(direction=a,url=p.url)
        elif a=="scroll":
            return scroll_result(await p.evaluate(SCROLL,v))
        elif a in ("verify","wait"):
            if a=="wait":
                if isinstance(v,int):
                    await asyncio.sleep(v/1000)
                    return {"elapsed_ms":v}
                if v=="condition:content":
                    baseline=getattr(self,"content_baseline",None)
                    if not baseline or baseline[:2]!=(p,p.url):
                        raise ValueError("No triggering action for this page")
                    await p.wait_for_function("""prior=>document.body.innerText.split('\\n')
                        .some(line=>line.trim()&&!prior.includes(line))""",arg=baseline[2].splitlines())
                    added=[line for line in (await self.visible_text()).splitlines()
                           if line.strip() and line not in baseline[2].splitlines()]
                    if not added:
                        raise ValueError("No new visible content")
                    self.content_baseline=None
                    return "\n".join(added)[:1000]
                if v.startswith("condition:"):
                    await p.wait_for_load_state(v[10:])
                    return {"condition":v[10:]}
                v=v.removeprefix("text:")
            if not v.strip():
                raise ValueError("Provide visible text")
            await p.get_by_text(v,exact=False).first.wait_for(state="visible")
            text=await p.locator("body").inner_text()
            if v not in text:
                raise ValueError("Literal text not present")
            if a=="verify":
                self.verification_text=text
            return v
        elif a=="extract":
            self.extraction_structure = None
            spec = getattr(self,"extraction_spec",None)
            source = {"url": p.url,
                      "title": (await p.title()) if hasattr(p,"title") else ""}
            if v=="links":
                links = await p.locator("a[href]").evaluate_all(
                    "es=>es.slice(0,30).map(e=>[e.innerText.slice(0,100),e.href.slice(0,400)])")
                structure = {"groups": [], "navigation": [], "forms": [], "links": links,
                             "records": [], "source": source, "truncated": False}
                apply_spec(spec, structure)
                links = structure.get("links", links)
                missing = validate_extraction(spec, structure, links)
                self.extraction_structure = structure
                if missing:
                    raise ValueError("Requested extraction did not include: "+", ".join(missing))
                return links
            if v=="tables":
                result = await p.locator("table").evaluate_all(
                    "es=>es.slice(0,3).map(t=>Array.from(t.rows).slice(0,15).map(r=>Array.from(r.cells).slice(0,8).map(c=>c.innerText.slice(0,60))))")
                self.extraction_structure = {"groups": [], "navigation": [], "forms": [],
                    "links": [], "records": [], "source": source, "tables": result, "truncated": len(result)>=3}
                return result
            heading=getattr(self.job,"read_heading",None)
            if heading:
                matches=[h for h in state.get("headings",[]) if h["label"]==heading and h["visible"]]
                if len(matches)!=1:
                    raise ValueError("Section moved or became ambiguous")
                text=await p.evaluate(SECTION,matches[0]["id"])
                self.extraction_structure={"groups": [], "navigation": [], "forms": [],
                    "records": [], "source": source, "truncated": False}
                return text
            target = p.locator("body")
            if getattr(self.job,"article_reading",False):
                main=p.locator("main:visible,article:visible,[role=main]:visible").first
                if await main.count():
                    target = main
            text = await target.inner_text()
            structure = await collect_structure(target)
            if isinstance(structure,dict):
                structure.setdefault("source",source)
                apply_spec(spec,structure)
                missing=validate_extraction(spec,structure,text)
                self.extraction_structure=structure
                if missing:
                    raise ValueError("Requested extraction did not include: "+", ".join(missing))
            return text[:5000]
        elif a in ("inspect","screenshot"):
            return "Observed" if a=="inspect" else None
