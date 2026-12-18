from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from .test_ledger import LivePage, workflow, sequence
from .test_contract import decision, run, Task, Job, URL, Audit


class Observed(LivePage):
    async def observe(self):
        page=await super().observe()
        if page["elements"]:
            page["elements"][0].update(tag="input",role="text")
            page["elements"][1].update(tag="button",role="submit")
        page.update(links=["https://example.org/info"],text=page["text"]+"\n"+"detail "*105)
        return page


class PlannerRegression(IsolatedAsyncioTestCase):
    async def test_persistent_extraction_proposals(self):
        job=workflow()
        job.task.max_steps=5
        browser=Observed(job,None)
        calls=[]
        async def planner(model,prompt,data,schema,image):
            calls.append(data)
            return decision("extract","text")
        self.assertEqual(await run(job,browser,planner),"completed")
        self.assertEqual(job.data["step"],5)
        self.assertEqual([r["action"] for r in job.data["evidence"]],["fill","click","verify","scroll","screenshot"])
        self.assertEqual(len(calls),10)
        self.assertEqual(len(job.data["rejections"]),10)
        self.assertEqual(calls[1]["correction"]["try_next"],dict(action="fill",target="1",value="Blue Notebook"))
        self.assertEqual(calls[1]["page"],job.data["observations"][0])
        self.assertEqual(calls[-1]["verified"],["Blue Notebook"])
        self.assertEqual(job.data["pending"],[])

    async def test_one_correction_and_full_unchanged_observation(self):
        job=workflow()
        browser=Observed(job,None)
        responses=iter([decision("extract","text"),*sequence()])
        calls=[]
        async def planner(model,prompt,data,schema,image):
            calls.append(data)
            return next(responses)
        self.assertEqual(await run(job,browser,planner),"completed")
        self.assertEqual(job.data["step"],5)
        self.assertEqual(calls[0]["alternatives"][0]["action"],"fill")
        self.assertEqual(calls[1]["pending"][0],"locate field")
        self.assertEqual(calls[1]["correction"]["rejected"]["action"],"extract")
        self.assertEqual(calls[-1]["page"],calls[-2]["page"])
        self.assertTrue(calls[-1]["page"]["links"])
        self.assertGreater(len(calls[-1]["page"]["text"]),550)

    async def test_explicit_duplicate_and_distinct_research(self):
        job=Job(Task(url=URL,task="Extract text and extract text and take a screenshot",max_steps=3),False)
        planner=AsyncMock(side_effect=[decision("extract","text"),decision("extract","text"),decision("screenshot")])
        self.assertEqual(await run(job,Observed(job,None),planner),"completed")
        self.assertEqual(len(job.data["evidence"]),3)

    async def test_ambiguous_and_read_only_do_not_infer_writes(self):
        class Ambiguous(Observed):
            async def observe(self):
                state=await super().observe()
                state["elements"].append(dict(state["elements"][0],id="3"))
                return state
        for cls,interactive in [(Ambiguous,True),(Observed,False)]:
            job=workflow()
            job.interactive=interactive
            browser=cls(job,None)
            planner=AsyncMock(return_value=decision("extract","text"))
            self.assertEqual(await run(job,browser,planner),"partial")
            self.assertFalse(browser.page.field.value)
            self.assertNotIn("review",job.data)
            self.assertIn("fill",job.data["pending"])

    async def test_bad_response_and_rejected_requirements_cannot_poison_plan(self):
        job=Job(Task(url=URL,task="Extract text and explain the content",max_steps=1),False)
        bad=decision("click","","1")
        bad.root.required.append("screenshot")
        planner=AsyncMock(side_effect=[ValueError("malformed JSON"),bad,decision("extract","text"),
            Audit(satisfied=True,citations=[1],summary="Verified")])
        self.assertEqual(await run(job,Observed(job,None),planner),"completed")
        self.assertEqual(job.data["step"],1)
        self.assertEqual(len(job.data["rejections"]),2)
        self.assertEqual(job.data["pending"],[])

    async def test_distinct_field_and_repeated_fill(self):
        class CityForm(Observed):
            async def observe(self):
                state=await super().observe()
                state["elements"][0]["label"]="City"
                return state
        job=Job(Task(url=URL,task="Fill the city field with São Paulo and take a screenshot",max_steps=2),True)
        planner=AsyncMock(side_effect=[decision("inspect"),decision("inspect"),
            decision("fill","São Paulo","1"),decision("fill","São Paulo","1")])
        browser=CityForm(job,None)
        self.assertEqual(await run(job,browser,planner),"completed")
        self.assertEqual(browser.page.field.value,"São Paulo")
        self.assertEqual([e["action"] for e in job.data["evidence"]],["fill","screenshot"])

    async def test_early_extract_not_credited_as_post_click_result(self):
        job=Job(Task(url=URL,task="Click the Search button and extract text",max_steps=2),True)
        planner=AsyncMock(side_effect=[decision("extract","text"),decision("click","","2")])
        self.assertEqual(await run(job,Observed(job,None),planner),"partial")
        self.assertIn("extract",job.data["pending"])
