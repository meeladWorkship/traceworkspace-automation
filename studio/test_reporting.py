import unittest
import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from .test_contract import Replay, Job, Task, URL, decision, Audit, run
from .core import PLAN, REVIEW
from .reporting import WRITE, compact_context


class ReportingTests(IsolatedAsyncioTestCase):

    async def test_ordered_read_only_report_without_inference(self):
        from .ledger import Objectives
        from .reporting import OutputPlan

        task = Task(
            url=URL,
            instructions=(
                "Inspect the page. Extract text. Extract links. "
                "Scroll to the bottom. Return to the top. "
                "Capture a screenshot. Generate a detailed report "
                "of the extracted content and verified actions."
            )
        )

        objectives = Objectives(task)
        output = OutputPlan(task, objectives.semantic)
        self.assertEqual(output.semantic, [])

        job = Job(task, False)
        planner = AsyncMock(
            side_effect=AssertionError("Unexpected model call")
        )

        class ReadOnlyReplay(Replay):
            async def start(self):
                await super().start()
                self.position = 0
                self.page.evaluate_all = AsyncMock(
                    return_value=[["Homepage", URL]]
                )

                async def scroll(script, value):
                    before = self.position
                    self.position = 700 if value == "bottom" else 0
                    return dict(
                        before=before,
                        after=self.position,
                        goal=self.position,
                        max=700
                    )

                self.page.evaluate = AsyncMock(side_effect=scroll)

            async def observe(self):
                page = await super().observe()
                page["scroll"] = self.position
                page["scrollMax"] = 700
                return page

        self.assertEqual(
            await run(job, ReadOnlyReplay(job, None), planner),
            "completed",
            str(job.data.get("pending"))
        )

        planner.assert_not_awaited()
        self.assertEqual(
            [e["action"] for e in job.data["evidence"]],
            ["extract", "extract", "scroll", "scroll", "screenshot"]
        )


    async def test_research_verifies_then_renders_without_extra_planning(self):
        job=Job(Task(url=URL,instructions="Extract the current edition, capture a screenshot and provide a structured report."),False)
        calls=[]
        steps=iter([decision("extract","text"),decision("screenshot")])
        async def ask(model,prompt,data,schema,image):
            calls.append((prompt,data))
            if prompt==PLAN:
                return next(steps)
            if "report" in str(data["unresolved"]) or "report" in data["task"]["instructions"]:
                return Audit(satisfied=False,citations=[],summary="The report was not generated.")
            return Audit(satisfied=True,citations=[1],summary="Current edition: Homepage")
        self.assertEqual(await run(job,Replay(job,None),ask),"completed")
        self.assertEqual([p for p,_ in calls],[PLAN,PLAN,REVIEW])
        self.assertIn("Homepage",job.data["review"]["summary"])
        self.assertIn(URL,job.data["review"]["summary"])
        self.assertEqual(job.data["step"],2)

    async def test_deterministic_extract_report(self):
        job=Job(Task(url=URL,task="Extract text and generate a report"),False)
        planner=AsyncMock(return_value=decision("extract","text"))
        self.assertEqual(await run(job,Replay(job,None),planner),"completed")
        self.assertEqual(planner.await_count,1)
        self.assertIn("Homepage",job.data["review"]["summary"])

    async def test_output_only_requests(self):
        for request in ["Summarize the page","Analyze the page","Explain the content","Write a concise summary"]:
            with self.subTest(request=request):
                job=Job(Task(url=URL,tasks=["Extract text",request]),False)
                planner=AsyncMock(side_effect=[decision("extract","text"),
                    Audit(satisfied=True,citations=[1],summary="Homepage is the page heading.")])
                self.assertEqual(await run(job,Replay(job,None),planner),"completed")
                self.assertEqual([c.args[1] for c in planner.await_args_list],[PLAN,WRITE])
                self.assertEqual(planner.await_args_list[-1].args[2]["evidence"][0]["result"],"Homepage")
                self.assertEqual(job.data["step"],1)

    async def test_semantic_check_precedes_analysis(self):
        job=Job(Task(url=URL,task="Extract the page title and explain its significance"),False)
        planner=AsyncMock(side_effect=[decision("extract","text"),
            Audit(satisfied=True,citations=[1],summary="Homepage"),
            Audit(satisfied=True,citations=[1],summary="Homepage identifies the starting page.")])
        self.assertEqual(await run(job,Replay(job,None),planner),"completed")
        self.assertEqual([c.args[1] for c in planner.await_args_list],[PLAN,REVIEW,WRITE])
        self.assertEqual(planner.await_args_list[1].args[2]["unresolved"],["extract the page title"])
        self.assertEqual(planner.await_args_list[2].args[2]["unresolved"],["explain its significance"])

    async def test_rejected_semantics_preserved(self):
        job=Job(Task(url=URL,task="Extract both authors and summarize their contributions"),False)
        planner=AsyncMock(side_effect=[decision("extract","text"),
            Audit(satisfied=False,citations=[1],summary="No authors are identified."),decision("blocked")])
        self.assertEqual(await run(job,Replay(job,None),planner),"partial")
        self.assertEqual([c.args[1] for c in planner.await_args_list],[PLAN,REVIEW,PLAN])
        self.assertNotIn("review",job.data)

    async def test_output_error_cannot_restart_browser(self):
        for answer in (Audit(satisfied=True,citations=[9],summary="Unsupported"),
                       Audit(satisfied=False,citations=[1],summary="Missing details"),
                       ValueError("Malformed output")):
            job=Job(Task(url=URL,task="Extract text and summarize it"),False)
            planner=AsyncMock(side_effect=[decision("extract","text"),answer,decision("wait",500)])
            self.assertEqual(await run(job,Replay(job,None),planner),"partial")
            self.assertEqual(planner.await_count,2)
            self.assertEqual(len(job.data["evidence"]),1)
            self.assertNotIn("review",job.data)

    async def test_no_retry_on_verifier_output_confusion(self):
        job=Job(Task(url=URL,task="Extract the title and provide a report"),False)
        planner=AsyncMock(side_effect=[decision("extract","text"),
            Audit(satisfied=False,citations=[],summary="The final report has not been generated."),decision("wait",500)])
        self.assertEqual(await run(job,Replay(job,None),planner),"partial")
        self.assertEqual(planner.await_count,2)

    async def test_context_compaction_is_wire_only(self):
        page=dict(elements=[dict(href=URL)],links=[URL],text="Title")
        self.assertNotIn("links",compact_context(dict(page=page))["page"])
        self.assertEqual(page["links"],[URL])
        text="".join(f"Record {i}\n" for i in range(180))
        data=dict(actions=[dict(after=dict(text=text,url=URL))],
                  evidence=[dict(action="extract",index=1,result=text,url=URL)])
        original=json.dumps(data)
        compact=compact_context(data)
        self.assertEqual(compact["evidence"][0]["result"],text)
        self.assertEqual(json.dumps(data),original)
        self.assertLess(len(json.dumps(compact)),len(original))


class StructuredReport(unittest.TestCase):
    def test_coordinated_output_and_evidence_sections(self):
        from .core import Task
        from .reporting import OutputPlan, execution_report
        plan = OutputPlan(Task(url="http://127.0.0.1:8765", instructions=
            "Inspect the page. Report verified actions, skipped actions and extracted links."),
            ["skipped actions","extracted links"])
        self.assertEqual(plan.outputs, ["Report verified actions, skipped actions and extracted links"])
        self.assertEqual(plan.semantic, [])
        report = execution_report({"pending":["Verify footer"], "evidence":[
            {"action":"extract","format":"links","result":["https://example.test/"]}],
            "actions":[{"action":"click","outcome":"failed","error":"Missing control"}]}, "partial")
        self.assertEqual(report["execution_summary"]["status"],"partial")
        self.assertEqual(report["verified_actions"],[])
        self.assertEqual(report["extracted_information"][0]["format"],"links")
        self.assertEqual(report["failures"][0]["error"],"Missing control")
        self.assertEqual(report["unresolved_requirements"],["Verify footer"])
