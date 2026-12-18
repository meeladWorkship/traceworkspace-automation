"""Browser observation doubles exercising the real run loop and ledger."""
from unittest import IsolatedAsyncioTestCase
from .test_studio import Job,Task,decision,Audit,run
from .browser import Browser

ROOT="https://example.org/"
FLOW=("Read the current article and extract the author, publication year and major themes. "
      "Locate and open the Timeline section. Extract three historical events. "
      "Find and open the linked Ada Example article in a new tab. Extract her biography and achievements. "
      "Close the new tab and return to the original article. Locate the Sources section, "
      "extract the first two citations, scroll to the top, capture a screenshot and generate a structured report.")

class Article(Browser):
    async def start(self):
        self.urls_list=[self.job.task.url]
        self.active=0
        self.y=0
        self.menu=False
        self.log=[]
    async def observe(self):
        links=[dict(id=str(i),label=name,tag="a",role="link",href=ROOT+path)
               for i,(name,path) in enumerate(self.links,1)]
        return dict(url=self.urls_list[self.active],active=self.active,tabs=list(self.urls_list),
            scroll=self.y,scrollMax=1800,text="Article body",elements=links+
            [dict(id="8",role="button",tag="button",menu=True,expanded=self.menu,label="Topics")],
            links=[e["href"] for e in links],
            headings=[dict(id=str(i+30),label=h,y=y,visible=y==self.y)
                      for i,(h,y) in enumerate(self.sections)])
    links=[("Ada Example","person"),("Contents","#toc"),("Archive","past"),("Delete","delete")]
    sections=[("Timeline",700),("Sources",1400)]
    async def capture(self,label):
        self.job.save_image(label,b"jpeg")
        return b"jpeg"
    async def act(self,d,state):
        self.log.append(d.action)
        if d.action=="scroll":
            old=self.y
            self.y=0 if d.value=="top" else old+d.value
            return dict(before=old,after=self.y,goal=self.y,max=1800,boundary="top" if not self.y else None)
        if d.action=="extract":
            return "Biography and achievements" if self.active else {
                0:"Author, 2020, themes",700:"Events A B C",1400:"Sources 1 and 2"}[self.y]
        if d.action=="click" and d.target=="8":
            self.menu=True
            return {"delivered":True}
        if d.action in ("new","click","open"):
            url=d.value or next(e["href"] for e in state["elements"] if e["id"]==d.target)
            if d.action=="new":
                self.urls_list.append(url)
                self.active=1
            else:
                self.urls_list[self.active]=url
            return dict(navigation="GET",requested=url,final=url)
        if d.action=="close":
            self.urls_list.pop()
            self.active=0
            return dict(active=0,closed=1)
        if d.action=="tab":
            self.active=d.value
            return dict(active=d.value)
        if d.action=="screenshot":
            return "Observed"
        raise ValueError("Unexpected action "+d.action)

class Binding(IsolatedAsyncioTestCase):
    async def execute(self,task,answers=(),interactive=False,article=Article):
        self.job=Job(Task(url=ROOT,instructions=task),interactive)
        self.browser=article(self.job,None)
        self.plans=[]
        replies=iter(answers)
        async def ask(model,prompt,data,schema,image):
            if schema==Audit:
                self.audit=data
                return Audit(satisfied=True,citations=[e["index"] for e in data["evidence"]],
                             summary="Findings supported by the observed pages.")
            self.plans.append(data)
            return next(replies,decision("blocked"))
        return await run(self.job,self.browser,ask)

    async def test_mixed_ordered_research(self):
        self.assertEqual(await self.execute(FLOW),"completed",self.job.data["logs"][-3:])
        self.assertEqual(self.browser.log,"extract scroll extract new extract close tab scroll extract scroll screenshot".split())
        self.assertFalse(self.plans)
        self.assertEqual([e["result"] for e in self.job.data["evidence"] if e["action"]=="extract"],
            ["Author, 2020, themes","Events A B C","Biography and achievements","Sources 1 and 2"])
        for i,s in enumerate(self.job.data["objectives"],1):
            self.assertEqual(s["depends_on"],[i-1] if i>1 else [])
            self.assertEqual(s["status"],"completed")
        self.assertIn("publication year",self.audit["unresolved"])
        self.assertIn("achievements",self.audit["unresolved"])
        self.assertEqual(self.job.data["evidence"][1]["proof"]["destination"],"Timeline")

    async def test_synonyms_and_anchor(self):
        for goal in ("Jump to the Contents section","Head over to Contents","Take me to the Contents heading"):
            with self.subTest(goal=goal):
                self.assertEqual(await self.execute(goal+" and collect dates."),"completed")
                self.assertEqual(self.browser.log,["click","extract"])
                self.assertEqual(self.job.data["evidence"][1]["url"],ROOT+"#toc")

    async def test_semantic_menu_label(self):
        status=await self.execute("Could you bring up the old material section? Then list the dates.",
                                  [decision("click","","3")])
        self.assertEqual(status,"completed")
        self.assertEqual(self.plans[0]["active_step"]["action"],"discover")
        self.assertEqual(self.browser.log,["click","extract"])
        self.assertEqual(self.job.data["objectives"][0]["url"],ROOT+"past")

    async def test_authorized_menu_and_read_only_boundary(self):
        task="Expand the Topics menu and collect the entries."
        self.assertEqual(await self.execute(task,interactive=True),"completed")
        self.assertTrue(self.browser.menu)
        self.assertEqual(await self.execute(task,[decision("click","","8")]),"failed")
        self.assertFalse(self.browser.menu)

    async def test_missing_section_or_sensitive_link_does_not_advance(self):
        status=await self.execute("Locate the missing section and extract text.",
                [decision("click","","4"),decision("extract","text"),decision("blocked")])
        self.assertEqual(status,"failed")
        self.assertFalse(self.browser.log)
        self.assertTrue(self.job.data["pending"])

    async def test_scroll_alone_is_not_heading_evidence(self):
        class Stale(Article):
            async def observe(self):
                page=await super().observe()
                if self.y:
                    page["headings"]=[]
                return page
        status=await self.execute("Jump to Timeline and extract text.",article=Stale)
        self.assertNotEqual(status,"completed")
        self.assertFalse(self.job.data["evidence"])

    async def test_two_sections_on_one_page(self):
        task="Open the Timeline section and extract events. Open the Sources section and extract citations."
        status=await self.execute(task,[decision("extract","text"),decision("extract","text")])
        self.assertEqual(status,"completed",self.job.data["logs"][-4:])
        self.assertEqual(self.browser.log,["scroll","extract","scroll","extract"])

    async def test_unfamiliar_navigation_after_tab(self):
        task="Open Ada Example in a new tab. Navigate toward the archive. Collect the dates."
        status=await self.execute(task,[decision("click","","3")])
        self.assertEqual(status,"completed",self.job.data["logs"][-4:])
        self.assertEqual(self.browser.log,["new","click","extract"])
