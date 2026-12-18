import json
import subprocess
import unittest
from unittest.mock import AsyncMock
from pydantic import ValidationError
from .test_studio import Simulation, Job, Task, URL, decision, Audit, run
from .contract import Decision, GROUPS
from .browser import SCROLL, scroll_result

def payload(action,value="",target=""):
    return dict(action=action,value=value,target=target,reason="reasoning")

class Contract(unittest.TestCase):
    def test_all_action_variants(self):
        valid={
            "open":("https://example.org",""), "new":(URL,""),
            "inspect":("",""), "click":("","1"), "double":("","1"),
            "type":("Test","1"), "fill":("  exact  ","1"), "clear":("","1"),
            "select":("Label","1"), "check":("","1"), "uncheck":("","1"),
            "key":("Enter","1"), "scroll":("bottom",""), "tab":(1,""),
            "close":("",""), "back":("",""), "forward":("",""), "reload":("",""),
            "wait":("visible",""), "extract":("links",""), "compare":("match",""), "screenshot":("",""),
            "verify":("visible",""), "vision":("",""), "finish":("",""), "blocked":("","")}
        self.assertEqual(set(valid),{a for names,*_ in GROUPS for a in names.split()})
        for a,(value,target) in valid.items():
            with self.subTest(action=a):
                obj=payload(a,value,target)
                parsed=Decision.model_validate_json(json.dumps(obj))
                self.assertEqual((parsed.action,parsed.value,parsed.target),(a,value,target))
                for bad in (dict(obj,target="reasoning"),dict(obj,value=True),
                            dict(obj,reasoning="bottom"),dict(obj,value={"reason":"text"}),
                            dict(obj,reason=None),{k:v for k,v in obj.items() if k!="value"}):
                    with self.assertRaises(ValidationError):
                        Decision.model_validate_json(json.dumps(bad))
                if not value:
                    with self.assertRaises(ValidationError):decision(a,"reasoning",target)
                if target:
                    with self.assertRaises(ValidationError):decision(a,value,"")

    def test_invalid_ranges_and_enums(self):
        for name,values in dict(scroll=["reasoning","100px","",0,-1000001,2.1,"3e2"],
                tab=["bottom",-1,"-1",6,1.0],extract=["xml",""],key=["Alt+F4",""],
                open=["javascript:void(0)","http://","https://x:y@host","https://host:99999"],
                wait=["  "],verify=[""],fill=[""],type=[""],select=[""]).items():
            for v in values:
                with self.subTest(action=name,value=v),self.assertRaises(ValidationError):
                    decision(name,v,"1" if name in ("key","fill","type","select") else "")

    def test_normalize(self):
        for value,expected in [(" DOWN ","down"),("+100",100),("-800",-800),("Bottom","bottom")]:
            self.assertEqual(decision("scroll",value).value,expected)
        self.assertEqual(decision("tab","0").value,0)
        self.assertEqual(decision("fill"," x ",3).target,"3")
        self.assertEqual(decision("verify","abc","1").value,"abc")

    def test_actual_scroll_function(self):
        js="""const scroll="""+SCROLL+""";
        global.document={scrollingElement:{scrollHeight:1400,clientHeight:400}};
        global.window={scrollY:0,scrollTo({top}){this.scrollY=top}};
        global.requestAnimationFrame=fn=>fn();
        (async()=>{for(const v of ['down','bottom','bottom','up',-80,500,'top','top'])
            console.log(JSON.stringify(await scroll(v)))})()
        """
        out=subprocess.check_output(["node","-e",js],text=True)
        rows=[scroll_result(json.loads(line)) for line in out.splitlines()]
        self.assertEqual([r["after"] for r in rows],[340,1000,1000,660,580,1000,0,0])
        self.assertFalse(rows[2]["moved"])
        self.assertEqual(rows[2]["boundary"],"bottom")
        self.assertEqual(rows[-1]["boundary"],"top")
        with self.assertRaises(ValueError):
            scroll_result(dict(before=0,after=0,goal=500,max=500))

class Replay(Simulation):
    async def start(self):
        await super().start()
        self.page.button.evaluate=AsyncMock(return_value=True)
        self.fixture_page=self.page
        self.page.evaluate=AsyncMock(return_value=dict(before=0,after=700,goal=700,max=700))
    async def observe(self):
        page=await super().observe()
        page["scroll"]=700 if self.page.evaluate.called else 0
        page["elements"][1]["label"]="Search"
        return page

class Loop(unittest.IsolatedAsyncioTestCase):
    async def test_recovery_and_remaining_work(self):
        job=Job(Task(url=URL,instructions="Search, scroll to bottom, verify results, extract text and take a screenshot.",max_steps=7),True)
        job.pause=AsyncMock()
        browser=Replay(job,None)
        steps=iter([payload("fill","Maple","1"),payload("click","","2"),
                    payload("scroll","reasoning"),"{",payload("scroll","bottom"),
                    payload("scroll","down"),payload("finish"),payload("verify","Results Maple"),
                    payload("finish"),payload("extract","text"),payload("finish"),
                    payload("screenshot")])
        reviews=[]
        async def planner(model,prompt,data,schema,image):
            if schema==Audit:
                reviews.append(data)
                return Audit(satisfied=True,citations=[3,4,5],summary="Done")
            raw=next(steps)
            return schema.model_validate_json(raw if isinstance(raw,str) else json.dumps(raw))
        self.assertEqual(await run(job,browser,planner),"completed")
        self.assertEqual(job.data["step"],6)
        self.assertEqual(len(reviews),1)
        browser.page.evaluate.assert_awaited_once_with(SCROLL,"bottom")
        job.pause.assert_not_awaited()
        self.assertEqual([e["action"] for e in job.data["evidence"]],
                         ["fill","click","scroll","verify","extract","screenshot"])
        self.assertEqual(job.data["evidence"][-1]["result"]["image"],job.data["images"][-1][0])
        self.assertEqual(job.data["pending"],[])

    async def test_bound_malformed(self):
        job=Job(Task(url=URL,task="scroll",max_steps=1),True)
        async def broken(*args):
            return decision("scroll","reasoning")
        planner=AsyncMock(side_effect=broken)
        browser=Replay(job,None)
        self.assertEqual(await run(job,browser,planner),"failed")
        self.assertEqual(job.data["step"],0)
        self.assertEqual(planner.await_count,4)
        browser.page.evaluate.assert_not_called()

    async def test_approval_scope(self):
        for label,fixture in [("Delete",True),("Search",False)]:
            job=Job(Task(url=URL,task="test"),True)
            browser=Replay(job,None)
            await browser.start()
            if not fixture:browser.fixture_page=None
            state=await browser.observe()
            state["elements"][1]["label"]=label
            browser.observe=AsyncMock(return_value=state)
            job.pause=AsyncMock()
            await browser.act(decision("click","","2"),state)
            job.pause.assert_awaited_once()
        job.interactive=False
        with self.assertRaisesRegex(ValueError,"authorization"):
            await browser.act(decision("click","","2"),state)

    async def test_failed_screenshot_no_credit(self):
        job=Job(Task(url=URL,task="Take screenshot",max_steps=1),True)
        browser=Replay(job,None)
        browser.capture=AsyncMock(return_value=None)
        planner=AsyncMock(return_value=decision("screenshot"))
        self.assertEqual(await run(job,browser,planner),"failed")
        self.assertEqual(job.data["evidence"],[])

    async def test_context_validation(self):
        task=Task(url=URL,task="test")
        state={"url":URL,"tabs":[URL],"elements":[dict(id="1",tag="button",label="Test")]}
        for d in [decision("tab",1),decision("close"),decision("open","https://other.test"),
                  decision("fill","x","1"),decision("check","","1"),decision("click","","2"),
                  decision("select","option","1")]:
            with self.subTest(action=d.action),self.assertRaises(ValueError):
                d.validate_page(state,task,True)

    async def test_retry_capture(self):
        job=Job(Task(url=URL,task="Take screenshot",max_steps=3),True)
        browser=Replay(job,None)
        capture=browser.capture
        async def flaky(label):
            return None if label.startswith("1 ") else await capture(label)
        browser.capture=flaky
        planner=AsyncMock(side_effect=[decision("screenshot"),decision("screenshot"),
            Audit(satisfied=True,citations=[1],summary="Captured")])
        self.assertEqual(await run(job,browser,planner),"completed")
        self.assertEqual(len(job.data["evidence"]),1)
        self.assertEqual(job.data["evidence"][0]["step"],2)

class Completion(unittest.IsolatedAsyncioTestCase):
    async def test_live_sequence_stops_before_wait_or_blocked(self):
        for budget in (6,20):
            with self.subTest(budget=budget):
                job=Job(Task(url=URL,instructions="Search, scroll to bottom, extract text, take screenshot and verify results",
                    expected=["Results Maple"],max_steps=budget),True)
                browser=Replay(job,None)
                steps=iter([decision("fill","Maple","1"),decision("click","","2"),decision("scroll","bottom"),
                    decision("extract","text"),decision("screenshot"),decision("verify","Results Maple"),
                    decision("wait","1000"),decision("blocked")])
                calls=[]
                async def ask(model,prompt,data,schema,image):
                    calls.append(schema)
                    if schema==Audit:
                        self.assertEqual([e["action"] for e in data["evidence"]],
                            ["fill","click","scroll","extract","screenshot","verify"])
                        return Audit(satisfied=True,citations=[2,3,4,5],summary="All objectives verified")
                    return next(steps)
                self.assertEqual(await run(job,browser,ask),"completed")
                self.assertEqual(calls,[Decision]*6+[Audit])
                self.assertEqual(job.data["pending"],[])
                self.assertEqual(job.data["step"],6)
                self.assertEqual(next(steps).action,"wait")

    async def test_duplicate_and_retained_verification(self):
        job=Job(Task(url=URL,task="Verify Homepage, extract text and take screenshot",max_steps=3),True)
        steps=iter([decision("verify","Homepage"),decision("extract","text"),
                    decision("verify","Homepage"),decision("screenshot")])
        contexts=[]
        async def ask(model,prompt,data,schema,image):
            if schema==Audit:
                return Audit(satisfied=True,citations=[1,2,3],summary="Done")
            contexts.append(data)
            return next(steps)
        self.assertEqual(await run(job,Replay(job,None),ask),"completed")
        self.assertEqual(contexts[-1]["verified"],["Homepage"])
        self.assertEqual(contexts[-1]["pending"],["screenshot"])
        self.assertEqual(len(job.data["evidence"]),3)

    async def test_incomplete_despite_empty_pending(self):
        for expected in ([],["Absent"]):
            job=Job(Task(url=URL,task="Verify both sections",expected=expected,max_steps=2),True)
            steps=[decision("verify","Homepage")]
            if not expected:
                steps.append(Audit(satisfied=False,citations=[1],summary="Second section missing"))
            planner=AsyncMock(side_effect=steps+[decision("blocked")])
            self.assertEqual(await run(job,Replay(job,None),planner),"partial")
            self.assertEqual(planner.await_count,len(steps)+1)
            self.assertNotIn("review",job.data)

    async def test_wait_modes(self):
        from unittest.mock import patch
        job=Job(Task(url=URL,task="Wait"),False)
        browser=Replay(job,None)
        await browser.start()
        page=browser.page
        state=await browser.observe()
        page.wait_for_load_state=AsyncMock()
        page.field.wait_for_element_state=AsyncMock()
        with patch("studio.browser.asyncio.sleep",new_callable=AsyncMock) as sleep,patch.object(page,"get_by_text",wraps=page.get_by_text) as text:
            for v in (1000,"1000","1000ms"):
                await browser.act(decision("wait",v),state)
                sleep.assert_awaited_with(1)
            d=decision("wait","enabled","1")
            d.validate_page(state,job.task,False)
            await browser.act(d,state)
            page.field.wait_for_element_state.assert_awaited_once_with("enabled")
            await browser.act(decision("wait","condition:load"),state)
            page.wait_for_load_state.assert_awaited_once_with("load")
            text.assert_not_called()
            page.text="1000"
            await browser.act(decision("wait","text:1000"),state)
            text.assert_called_once_with("1000",exact=False)
        for v in [0,-1,10001,"-1000","1.25","condition:bad","text:"]:
            with self.assertRaises(ValidationError):decision("wait",v)

    async def test_initial_expected_text_is_checked_on_finish(self):
        job=Job(Task(url=URL,task="Check page title",expected=["Homepage"]),False)
        planner=AsyncMock(side_effect=[decision("finish"),Audit(satisfied=True,citations=[1],summary="Visible")])
        self.assertEqual(await run(job,Replay(job,None),planner),"completed")
        self.assertEqual(job.data["evidence"][0]["result"],"Homepage")

    async def test_missing_screenshot_prevents_review(self):
        job=Job(Task(url=URL,task="Verify Homepage and take a screenshot"),False)
        planner=AsyncMock(side_effect=[decision("verify","Homepage"),decision("blocked")])
        self.assertEqual(await run(job,Replay(job,None),planner),"partial")
        self.assertEqual(job.data["pending"],["screenshot"])
        self.assertEqual(planner.await_count,2)
