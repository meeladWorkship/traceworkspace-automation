from unittest import IsolatedAsyncioTestCase
from .test_studio import Job, Task, decision, Audit, run
from .browser import Browser
from .reporting import compact_context

ROOT="https://example.org/"
GOAL=("Open the Catalog section and extract the newest title. "
      "Then navigate to the Guides section and identify the support resources. "
      "Open the Forum section and extract its main topics. "
      "Capture a screenshot of the final page and generate a detailed structured report with source URLs.")


class Pages(Browser):
    names=["Home","Catalog","Guides","Forum"]
    paths=["","products","help","discuss"]

    async def start(self):
        self.index=0

    async def observe(self):
        links=[dict(id=str(i),tag="a",role="a",label=self.names[i-1],href=ROOT+path)
               for i,path in enumerate(self.paths,1)]
        links.append(dict(links[-1],id="9"))
        return dict(url=ROOT+self.paths[self.index],text=self.names[self.index]+" data",
                    elements=links,links=[e["href"] for e in links])

    async def capture(self,label):
        self.job.save_image(label,b"jpeg")
        return b"jpeg"

    async def act(self,d,state):
        if d.action in ("click","open","new"):
            href=next(e["href"] for e in state["elements"] if e["id"]==d.target) if d.target else d.value
            self.index=self.paths.index(href.removeprefix(ROOT))
            return dict(navigation="GET",requested=href,final=href)
        if d.action=="extract":
            return state["text"]
        if d.action!="screenshot":
            raise AssertionError(d.action)


class ProgressTests(IsolatedAsyncioTestCase):
    async def execute(self,decisions,task=GOAL,citations=(2,4,6),pages=Pages,limit=10):
        self.job=Job(Task(url=ROOT,instructions=task,max_steps=limit),False)
        self.plans=[]
        self.audits=[]
        queue=iter(decisions)
        async def ask(model,prompt,data,schema,image):
            if schema==Audit:
                self.audits.append(data)
                return Audit(satisfied=True,citations=list(citations),
                    summary="; ".join(e["result"] for e in data["evidence"] if e["action"]=="extract"))
            self.plans.append(data)
            return next(queue,decision("blocked"))
        return await run(self.job,pages(self.job,None),ask)

    async def test_repeated_extraction_advances_and_retains_every_source(self):
        status=await self.execute([decision("click","","2")]+[decision("extract","text")]*6,limit=7)
        self.assertEqual(status,"completed")
        data=self.job.data
        self.assertEqual(data["step"],7)
        self.assertEqual(data["pending"],[])
        self.assertEqual(len(self.audits),1)
        self.assertEqual([e["action"] for e in data["evidence"]],
                         ["click","extract","click","extract","click","extract","screenshot"])
        self.assertEqual(data["rejections"][0]["try_next"]["target"],"3")
        self.assertEqual(self.plans[2]["current_objective"],"navigate to the Guides section")
        self.assertEqual(len({e["evidence_id"] for e in data["objectives"]}),7)
        for goal in data["objectives"]:
            self.assertEqual(goal["transitions"],["pending","active","verified","completed"])
        wire=compact_context(self.audits[0])
        self.assertEqual(wire["evidence"],self.audits[0]["evidence"])
        for goal in self.audits[0]["objectives"]:
            self.assertEqual(goal["url"],data["evidence"][goal["citation"]-1]["url"])
        for path,name in zip(Pages.paths[1:],Pages.names[1:]):
            self.assertIn(ROOT+path,data["review"]["summary"])
            self.assertIn(name+" data",data["review"]["summary"])
        self.assertEqual(data["objectives"][-1]["url"],ROOT+"discuss")

    async def test_repeated_navigation_is_not_another_objective(self):
        status=await self.execute([decision("open",ROOT+"products"),decision("extract","text"),
            decision("click","","2"),decision("extract","text")],
            task=["Visit Catalog","Extract text","Go to Guides","Extract text"],citations=(2,4))
        self.assertEqual(status,"completed")
        self.assertEqual([e["url"] for e in self.job.data["evidence"] if e["action"]=="extract"],
                         [ROOT+"products",ROOT+"help"])

    async def test_explicit_return_and_repeated_formats(self):
        steps=[decision("click","",str(i)) if i else decision("extract","text") for i in (2,0,3,0,2,0)]
        task="Visit Catalog and extract text. Visit Guides and extract text. Return to Catalog and extract text."
        self.assertEqual(await self.execute(steps,task),"completed")
        self.assertEqual(len(self.job.data["objectives"]),6)
        self.assertFalse(self.job.data.get("rejections"))

    async def test_missing_page_is_never_completed(self):
        status=await self.execute([decision("click","","2"),decision("extract","text"),decision("blocked")])
        self.assertEqual(status,"partial")
        self.assertEqual([s["status"] for s in self.job.data["objectives"]],
                         ["verified","verified","failed","pending","pending","pending","pending"])
        self.assertFalse(self.audits)
        self.assertNotIn("review",self.job.data)

    async def test_ambiguous_destinations_do_not_autoclick(self):
        class Ambiguous(Pages):
            async def observe(self):
                state=await super().observe()
                state["elements"].append(dict(state["elements"][1],id="8",href=ROOT+"other"))
                return state
        result=await self.execute([decision("extract","text")]*5,pages=Ambiguous)
        self.assertEqual(result,"failed")
        self.assertEqual(self.job.data["step"],0)
        self.assertEqual(len(self.plans[0]["alternatives"]),2)

    async def test_omitted_page_in_review_is_incomplete(self):
        result=await self.execute([decision("click","","2")]+[decision("extract","text")]*6,citations=(2,6))
        self.assertEqual(result,"partial")
        self.assertNotIn("review",self.job.data)
        self.assertEqual(self.job.data["objectives"][3]["status"],"failed")
        self.assertEqual(len(self.audits),1)

    async def test_initial_page_extraction_cannot_be_skipped(self):
        status=await self.execute([decision("click","","2"),decision("click","","2"),decision("extract","text")],
            task="Extract text. Then visit Catalog and extract text.",citations=(1,3),limit=3)
        self.assertEqual(status,"completed")
        self.assertEqual([e["url"] for e in self.job.data["evidence"]],[ROOT,ROOT+"products",ROOT+"products"])
        self.assertEqual(self.job.data["rejections"][0]["try_next"]["action"],"extract")
