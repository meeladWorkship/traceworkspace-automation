from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from .test_studio import Job, Task, decision, run, URL
from .test_planning import Observed

INSTRUCTIONS=("Locate the search field and enter Red Jacket. Click Search and verify the result contains Red Jacket. "
              "Clear the search field, enter Blue Bottle, click Search and verify the updated result contains Blue Bottle. "
              "Scroll to the bottom, then return to the top. Capture a screenshot and provide a detailed report of both searches.")


class Form(Observed):
    async def start(self):
        await super().start()
        self.y=0
        self.field_id="1"
        self.page.evaluate_handle=self.evaluate_handle
        self.page.button.click=AsyncMock(side_effect=self.submit)

    def submit(self):
        self.page.text="Result: "+self.page.field.value

    async def observe(self):
        state=await super().observe()
        state.update(scroll=self.y,scrollMax=660,text=self.page.text)
        if self.y:
            state.update(elements=[],text="End")
        else:
            state["elements"][0]["id"]=self.field_id
        return state

    async def act(self,d,state):
        if d.action=="scroll":
            old=self.y
            self.y=660 if d.value=="bottom" else 0
            if not self.y:
                self.field_id="4"
            return dict(before=old,after=self.y,max=660,goal=self.y,
                        boundary="bottom" if self.y else "top",moved=self.y!=old)
        return await super().act(d,state)

    async def evaluate_handle(self,js,key):
        return self.page.field if key==self.field_id else self.page.button


class SearchReplacementTests(IsolatedAsyncioTestCase):
    def objectives(self, instruction):
        from .ledger import Objectives
        return Objectives(Task(url=URL, task=instruction))

    def test_implicit_search_resubmission(self):
        obj = self.objectives(
            "Search for Wireless Keyboard and verify the displayed result. "
            "Replace the search with Gaming Laptop and verify the updated result."
        )
        self.assertEqual(
            [action for action, _ in obj.checks],
            ["fill", "key", "verify", "change", "key", "verify"]
        )
        self.assertEqual(obj.arguments[4], ("Enter", "search"))
        self.assertEqual(obj.arguments[5][0], "Gaming Laptop")

    def test_explicit_submission_not_duplicated(self):
        obj = self.objectives(
            "Search for Desk and verify the result. "
            "Replace the search query with Chair, "
            "submit using the Search button and verify the updated result."
        )
        self.assertEqual(
            [action for action, _ in obj.checks],
            ["fill", "key", "verify", "change", "click", "verify"]
        )

    def test_field_only_change_does_not_submit(self):
        obj = self.objectives("Replace the search with Chair.")
        self.assertEqual(
            [action for action, _ in obj.checks], ["change"]
        )

    def test_normal_field_change_does_not_submit(self):
        obj = self.objectives("Change country to Pakistan.")
        self.assertEqual(
            [action for action, _ in obj.checks], ["change"]
        )


class SequentialTests(IsolatedAsyncioTestCase):
    async def execute(self,steps,task=INSTRUCTIONS,limit=18):
        self.job=Job(Task(url=URL,task=task,max_steps=limit),True)
        self.form=Form(self.job,None)
        self.plans=[]
        queue=iter(steps)
        async def planner(model,prompt,data,schema,image):
            self.plans.append(data)
            return next(queue,decision("blocked"))
        return await run(self.job,self.form,planner)

    def prefix(self):
        return [decision("fill","Red Jacket","1"),decision("click","","2"),decision("verify","Red Jacket")]

    async def test_overwrite_and_input_verification_rejected(self):
        steps=self.prefix()+[decision("fill","Blue Bottle","1"),decision("fill","Blue Bottle","1"),
            decision("click","","2"),decision("fill","Red Jacket","1"),
            decision("scroll","bottom"),decision("verify","Red Jacket","1"),decision("screenshot")]
        self.assertEqual(await self.execute(steps,limit=10),"completed")
        data=self.job.data
        self.assertEqual([e["action"] for e in data["evidence"]],
            ["fill","click","verify","clear","fill","click","verify","scroll","scroll","screenshot"])
        self.assertEqual([e["result"] for e in data["evidence"] if e["action"]=="verify"],["Red Jacket","Blue Bottle"])
        self.assertEqual(self.form.page.field.value,"Blue Bottle")
        self.assertNotIn("Red Jacket",self.form.page.text)
        self.assertEqual(self.form.page.button.click.await_count,2)
        self.assertEqual([s["id"] for s in data["objectives"]],list(range(1,11)))
        for i,s in enumerate(data["objectives"]):
            self.assertEqual(s["depends_on"],[i] if i else [])
            self.assertEqual(s["evidence_id"],data["evidence"][i]["id"])
            self.assertEqual(s["status"],"completed")
        self.assertEqual([e["result"]["boundary"] for e in data["evidence"] if e["action"]=="scroll"],["bottom","top"])
        self.assertEqual(self.form.y,0)

    async def test_input_and_visible_text_are_not_interchangeable(self):
        task=["Fill the search field with Paper","Verify the search input value is Paper",
              "Click Search","Verify the result contains Paper"]
        steps=[decision("fill","Paper","1"),decision("verify","Paper"),decision("click","","2"),
               decision("verify","Paper","1")]
        self.assertEqual(await self.execute(steps,task),"completed")
        data=self.job.data
        self.assertEqual([s["scope"] for s in data["objectives"] if s["action"]=="verify"],["input","visible"])
        self.assertEqual([e["target"] for e in data["evidence"] if e["action"]=="verify"],["1",""])
        self.assertEqual(len(data["rejections"]),2)

    async def test_missing_second_verification_cannot_finish(self):
        steps=self.prefix()+[decision("clear","","1"),decision("fill","Blue Bottle","1"),
                             decision("click","","2"),decision("blocked")]
        self.assertEqual(await self.execute(steps),"partial")
        self.assertEqual(self.job.data["objectives"][6]["status"],"failed")
        self.assertEqual(self.job.data["objectives"][2]["status"],"verified")
        self.assertNotIn("review",self.job.data)

    async def test_offscreen_reacquisition_uses_new_id(self):
        task="Enter North into the search field. Scroll to the bottom. Clear the search field. Enter South."
        steps=[decision("fill","North","1"),decision("scroll","bottom"),decision("clear","","1"),
               decision("clear","","1"),decision("fill","South","4")]
        self.assertEqual(await self.execute(steps,task),"completed")
        ev=self.job.data["evidence"]
        self.assertEqual([e["action"] for e in ev],["fill","scroll","scroll","clear","fill"])
        self.assertEqual(ev[3]["target"],"4")
        self.assertEqual(self.form.page.field.value,"South")

    async def test_same_types_and_identical_values_are_distinct(self):
        task="Enter Amber. Click Search. Verify result contains Amber. Clear the search field. Enter Amber."
        self.assertEqual(await self.execute([decision("fill","Amber","1"),decision("click","","2"),
            decision("verify","Amber"),decision("clear","","1"),decision("fill","Amber","1")],task),"completed")
        self.assertEqual(len(set(s["evidence_id"] for s in self.job.data["objectives"])),5)

    async def test_opposite_scroll_requires_both_boundaries(self):
        task="Scroll to the bottom. Return to the top. Take a screenshot."
        self.assertEqual(await self.execute([decision("scroll","bottom"),decision("scroll","bottom"),
            decision("screenshot")],task),"completed")
        self.assertEqual([e["parameters"]["value"] for e in self.job.data["evidence"]],["bottom","top",""])

    async def test_quoted_values_and_empty_input(self):
        task=['Enter "North Wing" into the search field','Verify the search input contains "North Wing"',
              'Clear the search field','Verify the search input is empty']
        steps=[decision("fill","North Wing","1"),decision("verify","North Wing","1"),
               decision("clear","","1"),decision("verify","","1")]
        self.assertEqual(await self.execute(steps,task),"completed")
        self.assertEqual(self.job.data["objectives"][-1]["value"],"")

    async def test_substitution_cannot_overwrite_earlier_result(self):
        steps=self.prefix()+[decision("clear","","1"),decision("fill","Red Jacket","1"),
            decision("click","","2"),decision("verify","Red Jacket"),decision("scroll","bottom"),
            decision("scroll","top"),decision("screenshot")]
        self.assertEqual(await self.execute(steps),"completed")
        self.assertEqual([e["result"][1] for e in self.job.data["evidence"] if e["action"]=="fill"],
                         ["Red Jacket","Blue Bottle"])
        self.assertEqual(len(self.job.data["rejections"]),2)
