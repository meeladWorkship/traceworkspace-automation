from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from .test_contract import Replay, Job, Task, URL, decision, Audit, run
from .test_studio import server

class LivePage(Replay):
    async def start(self):
        await super().start()
        self.page.evaluate.return_value=dict(before=0,after=666,goal=666,max=666)

    async def observe(self):
        state=await super().observe()
        state["elements"][0]["label"]="Search products"
        if state["scroll"]:
            state.update(scroll=666,text="End of page",elements=[])
        return state

def workflow():
    return Job(Task(url=URL,instructions=(
        "Inspect the webpage, locate the search field, enter Blue Notebook, "
        "click the Search button, verify that the results contain Blue Notebook, "
        "scroll to the bottom, capture a screenshot and report the results.")),True)

def sequence():
    return [decision("fill","Blue Notebook","1"),decision("click","","2"),
            decision("scroll","bottom"),decision("verify","Blue Notebook"),decision("screenshot")]

class LedgerTests(IsolatedAsyncioTestCase):
    async def test_live_run_never_reaches_contradictory_review(self):
        job=workflow()
        planner=AsyncMock(side_effect=sequence()+[
            Audit(satisfied=False,citations=[],summary="Missing click"),
            decision("wait",2000),decision("extract","text"),decision("blocked")])
        self.assertEqual(await run(job,LivePage(job,None),planner),"completed")
        self.assertEqual(planner.await_count,5)
        data=server.lookup(job.id)
        self.assertEqual(data["review"]["source"],"execution")
        self.assertEqual(data["review"]["citations"],[1,2,3,4,5])
        self.assertEqual(data["pending"],[])
        self.assertEqual([e["action"] for e in data["evidence"]],[d.action for d in sequence()])
        click=data["actions"][1]
        self.assertEqual(click["id"],data["evidence"][1]["id"])
        self.assertEqual(click["name"],"Search")
        self.assertEqual(click["outcome"],"verified")
        self.assertEqual(click["before"]["text"],"Homepage")
        self.assertIn("Blue Notebook",click["after"]["text"])
        self.assertEqual(data["actions"][2]["result"]["after"],666)
        self.assertEqual(data["actions"][0]["parameters"]["value"],"Blue Notebook")
        self.assertNotIn("reason",click)

    async def test_missing_or_mismatched_facts(self):
        for index,missing in [(0,"fill"),(1,"click"),(2,"scroll"),(3,"verify"),(4,"screenshot")]:
            with self.subTest(missing=missing):
                job=workflow()
                steps=sequence()
                steps.pop(index)
                if index in (0,1):
                    steps[2]=decision("verify","Homepage")
                planner=AsyncMock(side_effect=steps+[decision("blocked")])
                self.assertEqual(await run(job,LivePage(job,None),planner),"partial")
                self.assertIn(missing,job.data["pending"])
                self.assertNotIn("review",job.data)

    async def test_long_history_and_semantic_review(self):
        job=Job(Task(url=URL,task="Click the Search button, extract text and explain its significance.",max_steps=30),True)
        steps=iter([decision("click","","2")]+[decision("wait",n) for n in range(1,23)]+[decision("extract","text")])
        reviews=[]
        plans=[]
        async def ask(model,prompt,data,schema,image):
            if schema!=Audit:
                plans.append(data)
                return next(steps)
            reviews.append(data)
            return Audit(satisfied=True,citations=[1,24],summary="Meaning established")
        self.assertEqual(await run(job,Replay(job,None),ask),"completed")
        self.assertEqual(len(reviews),1)
        self.assertEqual(plans[-1]["interactions"],[[1,"click","Search",""]])
        self.assertEqual(len(plans[-1]["history"]),4)
        r=reviews[0]
        self.assertEqual(len(r["actions"]),24)
        self.assertEqual(r["evidence"][0]["name"],"Search")
        self.assertEqual(r["actions"][0]["after"]["text"],"Homepage\nResults ")
        self.assertEqual(r["unresolved"],["explain its significance"])
        r["actions"][0]["after"]["text"]="mutated"
        self.assertNotEqual(job.data["actions"][0]["after"]["text"],"mutated")

    async def test_failed_click_is_not_evidence(self):
        job=Job(Task(url=URL,task="Click the Search button"),True)
        class Inert(Replay):
            async def start(self):
                await super().start()
                self.page.button.click=AsyncMock()
        planner=AsyncMock(side_effect=[decision("click","","2"),decision("blocked")])
        self.assertEqual(await run(job,Inert(job,None),planner),"failed")
        self.assertEqual(job.data["actions"][0]["outcome"],"failed")
        self.assertFalse(job.data["evidence"])

    async def test_contradiction_cannot_remove_facts_or_trigger_repeat_review(self):
        job=Job(Task(url=URL,task="Click the Search button and explain the page meaning."),True)
        calls=[]
        steps=iter([decision("click","","2"),decision("wait",1),decision("blocked")])
        async def ask(model,prompt,data,schema,image):
            if schema==Audit:
                calls.append(data)
                return Audit(satisfied=False,citations=[],summary="No click occurred")
            return next(steps)
        self.assertEqual(await run(job,Replay(job,None),ask),"partial")
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0]["unresolved"],["explain the page meaning"])
        self.assertEqual(job.data["evidence"][0]["outcome"],"verified")
        self.assertEqual(job.data["evidence"][0]["name"],"Search")
        self.assertNotIn("click",job.data["pending"])
