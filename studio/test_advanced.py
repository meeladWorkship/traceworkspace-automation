"""Contract-level integration with real executor and controlled Playwright doubles."""
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
import json
from .test_studio import Job, Task, decision, Audit, run
from .browser import Browser, DOM, SCROLL, FIXTURE
from .events import ARM, submission
from .contract import Decision, GROUPS

LAB=FIXTURE+"advanced.html"
DETAILS=FIXTURE+"details.html"
ROOT=Path(__file__).resolve().parents[1]/"fixtures"
TASK=("Enter Oak Desk in the search field and press Enter using the keyboard. "
      "Verify the search result contains Oak Desk. Fill Full Name with Ada Sample and Email with ada@example.org. "
      "Select United Kingdom from the Country dropdown. Select Business account type. Check Receive updates. "
      "Enter Trial message in the Message field. Click Save Profile and verify the saved profile contains the entered information. "
      "Click Load Content and wait until Dynamic content loaded successfully appears. Open Details in New Tab, "
      "switch to the new tab and extract product name, price and availability. Return to the original tab, "
      "scroll to the bottom, capture a screenshot and generate a detailed report of all completed operations.")

class Control:
    def __init__(self,page,i,tag,role,label,name="",value=""):
        self.page=page
        self.item=dict(id=str(i),tag=tag,role=role,label=label,name=name,value=value)
        if role in ("radio","checkbox"):
            self.item["checked"]=False
        if i<=10:self.item.update(formAction=LAB,formMethod="get")
        if i>8:self.item["offscreen"]=True
    def as_element(self):return self
    async def is_visible(self):return True
    async def scroll_into_view_if_needed(self):self.page.scrolled=True
    async def input_value(self):return self.item["value"]
    async def fill(self,v):self.item["value"]=v
    async def type(self,v):self.item["value"]+=v
    async def select_option(self,label):
        self.item["value"]=label
        return [label]
    async def set_checked(self,state):self.item["checked"]=state
    async def is_checked(self):return self.item["checked"]
    async def evaluate(self,script,arg):
        if script==ARM:
            self.page.event=dict(fired=False,submitted=False,fields=[])
            return dict(text=self.page.text,submit="formAction" in self.item and self.item["role"]=="submit")
        return self.item["value"]==arg
    async def press(self,key):
        if key=="End":return
        self.page.event.update(fired=True)
        if key=="Enter":
            self.page.event.update(submitted=True)
            self.page.text+="\nSearch result: "+self.item["value"]
    async def dblclick(self):
        self.page.event.update(fired=True)
        self.page.text+="\nDouble activated"
    async def click(self):
        p=self.page
        p.event.update(fired=True)
        if self.item["id"]=="10":
            pairs=[(f.item["name"],f.item["value"]) for f in p.fields if f.item["name"] and f.item.get("checked",True)]
            p.event.update(submitted=True,fields=pairs)
            if not p.suppress:
                p.text+="\nProfile saved successfully\n"+json.dumps(dict(pairs),indent=2)
        if self.item["id"]=="11":p.loading=True


class Page:
    def __init__(self,ctx):
        self.ctx=ctx
        self.url="about:blank"
        self.closed=self.loading=self.scrolled=self.suppress=False
        self.y=0
        self.fields=[Control(self,n,*args) for n,args in enumerate([
            ("input","text","Search products"),("button","submit","Search"),
            ("input","text","Full Name","name"),("input","email","Email","email"),
            ("select","select-one","Country","country"),("input","radio","Personal","account","Personal"),
            ("input","radio","Business","account","Business"),("input","checkbox","Receive updates","updates","Yes"),
            ("textarea","textarea","Message","message"),("button","submit","Save Profile"),
            ("button","submit","Load Content"),("a","a","Open Details in New Tab")],1)]
        self.fields[4].item["options"]=["Pakistan","United Kingdom","United States"]
        self.fields[-1].item.update(href=DETAILS,newTab=True)
    async def goto(self,url,**kwargs):
        self.url=url
        body=(ROOT/url.rsplit("/",1)[-1]).read_bytes()
        self.text="Advanced Browser Automation Lab" if url==LAB else "Product: Wireless Keyboard\nPrice: $49\nStatus: Available"
        return SimpleNamespace(body=AsyncMock(return_value=body),url=url,status=200)
    def once(self,*args):pass
    async def wait_for_load_state(self,*args):pass
    def is_closed(self):return self.closed
    async def close(self):self.closed=True;self.ctx.pages.remove(self)
    async def bring_to_front(self):self.ctx.front=self
    async def go_back(self,**kwargs):return await self.goto(LAB)
    async def go_forward(self,**kwargs):return await self.goto(DETAILS)
    async def evaluate_handle(self,script,target):
        return self.fields[int(target)-1]
    async def evaluate(self,script,arg=None):
        if script==DOM:
            return dict(url=self.url,scroll=self.y,scrollMax=800,text=self.text,
                        elements=[dict(f.item) for f in self.fields] if self.url==LAB else [],
                        links=[DETAILS] if self.url==LAB else [])
        if script==SCROLL:
            old=self.y
            self.y=800 if arg=="bottom" else 0
            return dict(before=old,after=self.y,goal=self.y,max=800)
        if "__traceEvent" in script:return self.event
        raise AssertionError(script)
    def get_by_text(self,text,**kwargs):
        async def wait_for(state):
            if self.loading:
                self.text+="\nDynamic content loaded successfully"
                self.loading=False
            if text not in self.text:raise ValueError("No such result")
        return SimpleNamespace(first=SimpleNamespace(wait_for=wait_for))
    def locator(self,selector):return self
    async def inner_text(self):return self.text
    async def screenshot(self,**kwargs):return b"jpeg"

class Context:
    def __init__(self):self.pages=[]
    def set_default_timeout(self,*args):pass
    async def route(self,*args):pass
    async def route_web_socket(self,*args):pass
    async def new_page(self):
        p=Page(self)
        self.pages.append(p)
        return p


class Advanced(IsolatedAsyncioTestCase):
    def setup_job(self,instructions=TASK):
        self.job=Job(Task(url=LAB,instructions=instructions,max_steps=40),True)
        self.job.pause=AsyncMock()
        self.ctx=Context()
        self.browser=Browser(self.job,self.ctx)
    async def planner(self,model,prompt,data,schema,image):
        if schema==Audit:
            citations=[e["index"] for e in data["evidence"] if e["action"] in ("verify","extract")]
            return Audit(satisfied=True,citations=citations,summary="Profile verified. Product price $49, available.")
        step=data["active_step"]
        if step["action"]=="key":return decision("click","","2")
        if step["action"]=="fill" and step["target"]=="email":return decision("fill",step["value"],"3")
        if step["action"]=="click" and step["target"]=="save profile":return decision("verify","Ada Sample","3")
        if step["action"]=="click" and step["target"]=="load content":return decision("click","","99")
        a=data["alternatives"][0]
        return Decision(**a,reason="observed")
    async def test_fixture_end_to_end(self):
        self.setup_job()
        result=await run(self.job,self.browser,self.planner)
        data=self.job.data
        self.assertEqual(result,"completed",data["logs"][-4:])
        self.job.pause.assert_not_awaited()
        self.assertEqual([e["action"] for e in data["evidence"]],
            "fill key verify fill fill select check check fill click verify click wait new tab extract tab scroll screenshot".split())
        self.assertEqual(data["evidence"][1]["target"],"1")
        self.assertEqual(data["evidence"][4]["target"],"4")
        self.assertTrue(data["evidence"][9]["result"]["submission"]["verified"])
        self.assertEqual(data["evidence"][10]["target"],"")
        self.assertIn("$49",data["evidence"][15]["result"])
        self.assertEqual(data["evidence"][15]["url"],DETAILS)
        self.assertEqual(self.browser.page.url,LAB)
        self.assertTrue(self.browser.page.scrolled)
        self.assertIn("Submitted values matched",data["review"]["summary"])
        self.assertIn("Condition met",data["review"]["summary"])
        self.assertEqual(len(data["rejections"]),4)
        self.assertEqual(data["pending"],[])
    async def test_incomplete_submission(self):
        self.setup_job()
        original=self.browser.start
        async def suppress():
            await original()
            self.browser.page.suppress=True
        self.browser.start=suppress
        self.assertEqual(await run(self.job,self.browser,self.planner),"partial")
        self.assertNotIn("review",self.job.data)
        self.assertFalse(self.job.data["evidence"][9]["result"]["submission"]["verified"])
    async def test_other_actions(self):
        self.setup_job()
        b=self.browser
        await b.start()
        async def execute(a,v="",t=""):
            state=await b.observe()
            d=decision(a,v,t)
            d.validate_page(state,self.job.task,True)
            return await b.act(d,state)
        self.assertEqual(await execute("inspect"),"Observed")
        self.assertEqual((await execute("type","abc","1"))[1],"abc")
        self.assertEqual((await execute("clear","","1"))[1],"")
        await execute("check","","8")
        self.assertFalse((await execute("uncheck","","8"))[1])
        self.assertTrue((await execute("double","","11"))["delivered"])
        await execute("open",DETAILS)
        self.assertEqual((await execute("back"))["url"],LAB)
        self.assertEqual((await execute("forward"))["url"],DETAILS)
        await execute("back")
        await execute("click","","12")
        self.assertEqual(len(self.ctx.pages),2)
        self.assertEqual((await execute("close"))["url"],LAB)
    async def test_vision_and_terminal_actions(self):
        for a,status in (("finish","completed"),("blocked","failed")):
            self.setup_job("Check page title")
            self.job.task.expected=["Advanced Browser Automation Lab"] if a=="finish" else []
            responses=iter([decision("vision"),decision(a)])
            async def ask(model,prompt,data,schema,image):
                if schema==Audit:return Audit(satisfied=a=="finish",citations=[1],summary="Checked")
                d=next(responses)
                if d.action==a:self.assertEqual(image,b"jpeg")
                return d
            self.assertEqual(await run(self.job,self.browser,ask),status)
    async def test_sensitive_or_untrusted_control_still_pauses(self):
        self.setup_job()
        await self.browser.start()
        self.browser.page.fields[10].item["label"]="Delete order"
        await self.browser.act(decision("click","","11"),await self.browser.observe())
        self.job.pause.assert_awaited_once()
        self.browser.trusted_pages.clear()
        await self.browser.act(decision("select","Pakistan","5"),await self.browser.observe())
        self.assertEqual(self.job.pause.await_count,2)
    def test_submission_requires_new_output_and_correct_values(self):
        fields=[("city","Rome")]
        self.assertFalse(submission(fields,"Rome","Rome")["verified"])
        self.assertFalse(submission(fields,"",'{"city":"Paris"}')["verified"])
        self.assertTrue(submission(fields,"",'{"city":"Rome"}')["verified"])

    async def test_double_click_cannot_be_replaced_by_click(self):
        self.setup_job("Double-click Load Content")
        planner=AsyncMock(return_value=decision("click","","11"))
        self.assertEqual(await run(self.job,self.browser,planner),"completed")
        self.assertEqual([e["action"] for e in self.job.data["evidence"]],["double"])

    async def test_radio_uncheck_and_wrong_control_are_rejected(self):
        self.setup_job()
        await self.browser.start()
        state=await self.browser.observe()
        for d in [decision("uncheck","","7"),decision("fill","abc","8"),decision("select","Pakistan","1")]:
            with self.assertRaises(ValueError):
                d.validate_page(state,self.job.task,True)

    async def test_same_url_different_bytes_needs_confirmation(self):
        self.setup_job()
        p=await self.ctx.new_page()
        self.browser.page=p
        original=p.goto
        async def modified(url,**kwargs):
            response=await original(url)
            response.body=AsyncMock(return_value=b"changed")
            return response
        p.goto=modified
        await self.browser.goto(LAB)
        await self.browser.act(decision("check","","8"),await self.browser.observe())
        self.job.pause.assert_awaited_once()

    async def test_condition_is_not_numeric_text(self):
        self.setup_job()
        await self.browser.start()
        await self.browser.act(decision("wait","condition:domcontentloaded"),await self.browser.observe())
        self.assertEqual(decision("key","enter","1").value,"Enter")
