"""Offline terminal lifecycle tests using controlled HTTP streams and browser evidence."""
import asyncio
import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock,Mock,patch
from .core import Audit,encode,REVIEW,run
from .inference import chat
from .review import extracted,inconsistency
from .test_contract import Job,Task,URL,Replay,decision
from . import test_stress as stress


class FinalReview(IsolatedAsyncioTestCase):
    async def execute(self,*answers):
        self.job=Job(Task(url=URL,task="Extract the current edition."),False)
        self.ask=AsyncMock(side_effect=[decision("extract","text"),*answers])
        return await run(self.job,Replay(self.job,None),self.ask)

    async def test_conflicting_verdict_requires_independent_correction(self):
        bad=Audit(satisfied=False,citations=[1],summary="All unresolved findings are satisfied.")
        self.assertEqual(await self.execute(bad,bad),"partial")
        self.assertEqual(self.ask.await_count,3)
        self.assertEqual(self.job.data["step"],1)
        self.assertNotIn("review",self.job.data)
        self.assertIn("correction",self.ask.await_args.args[2])
        fixed=Audit(satisfied=True,citations=[1],summary="Homepage is the current edition.")
        self.assertEqual(await self.execute(bad,fixed),"completed")
        self.assertEqual(self.job.data["review"]["summary"].splitlines()[0],fixed.summary)

    async def test_uncited_reference_and_negative_summary(self):
        for text in ("Verified via evidence index 25.","See [3].","Requirements not satisfied."):
            bad=Audit(satisfied=True,citations=[1],summary=text)
            self.assertTrue(inconsistency(bad,{1,3,25}))
            self.assertEqual(await self.execute(bad,bad),"partial")
            self.assertEqual(self.job.data["step"],1)

    async def test_unambiguous_fields_only(self):
        needed=["extract item name","price","availability"]
        text="Item Details\nItem: Lamp\nPrice: $8\nStatus: Available"
        self.assertTrue(extracted(needed,text))
        for invalid in (text+"\nPrice: $9",text.replace("Available","Unknown"),text.replace("Price:","Cost:")):
            self.assertFalse(extracted(needed,invalid))

    async def test_bound_submissions_and_extraction_no_review(self):
        original=stress.FormPage.goto
        async def titled(page,url,**kw):
            result=await original(page,url,**kw)
            if url!=stress.LAB:
                page.text="Product Details\n"+page.text
            return result
        case=stress.Stress()
        with patch.object(stress.FormPage,"goto",titled):
            data=await case.workflow()
        self.assertEqual(case.status,"completed")
        self.assertEqual(data["step"],30)
        self.assertEqual(data["verification_pending"],[])
        self.assertEqual(data["model_call_count"],1)
        self.assertGreater(data["model_calls"][0]["request_bytes"],0)
        self.assertTrue({3,6,14,20,25}<=set(data["review"]["citations"]))
        for value in ("Original request","Revised request","$49"):
            self.assertIn(value,data["review"]["summary"])

    async def test_wire_omits_unrelated_history_and_keeps_indices(self):
        data=dict(unresolved=["extract edition"],task={"instructions":"old instructions"},
                  actions=[{"before":"large snapshot"}],evidence=[
                  dict(index=1,action="fill",result="old value",url=URL),
                  dict(index=25,action="extract",result="Edition 2",url=URL)])
        payload=json.loads(encode("model",REVIEW,data,Audit))
        sent=json.loads(payload["messages"][1]["content"])
        self.assertEqual(sent,dict(unresolved=data["unresolved"],evidence=data["evidence"][1:]))

    async def test_deadline_during_review_preserves_evidence(self):
        self.job=Job(Task(url=URL,task="Extract the current edition."),False)
        self.job.deadline=asyncio.get_running_loop().time()+0.15
        async def slow(model,prompt,*args):
            if prompt==REVIEW:
                await asyncio.Event().wait()
            return decision("extract","text")
        with self.assertRaises(TimeoutError):
            await run(self.job,Replay(self.job,None),slow)
        data=self.job.data
        self.assertEqual(data["interrupted_phase"],"verification")
        self.assertEqual(data["model_calls"][-1]["status"],"timed out")
        self.assertEqual(data["model_call_count"],2)
        self.assertEqual(len(data["evidence"]),1)
        self.assertGreater(data["verification_ms"],0)

    async def test_cancel_inflight_request_closes_stream(self):
        reader=asyncio.StreamReader()
        writer=Mock()
        started=asyncio.Event()
        writer.drain=AsyncMock(side_effect=started.set)
        with patch("asyncio.open_connection",AsyncMock(return_value=(reader,writer))):
            task=asyncio.create_task(chat("http://localhost",b"{}"))
            await asyncio.wait_for(started.wait(),1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        writer.transport.abort.assert_called_once()

    async def test_chunked_response(self):
        reader=asyncio.StreamReader()
        reader.feed_data(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n")
        writer=Mock()
        writer.drain=AsyncMock()
        with patch("asyncio.open_connection",AsyncMock(return_value=(reader,writer))):
            self.assertEqual(await chat("http://localhost",b"{}"),{})
        writer.transport.abort.assert_called_once()

    async def test_cancel_report_retains_verified_actions(self):
        job=Job(Task(url=URL,task="Extract text and summarize it."),False)
        started=asyncio.Event()
        async def ask(model,prompt,data,schema,image):
            if schema==Audit:
                started.set()
                await asyncio.Event().wait()
            return decision("extract","text")
        task=asyncio.create_task(run(job,Replay(job,None),ask))
        await asyncio.wait_for(started.wait(),1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(job.data["interrupted_phase"],"report")
        self.assertEqual(job.data["model_calls"][-1]["status"],"cancelled")
        self.assertEqual(job.data["verification_pending"],[])
        self.assertEqual(len(job.data["evidence"]),1)

    async def test_no_second_review_on_blocked(self):
        bad=Audit(satisfied=False,citations=[1],summary="No edition is shown.")
        self.assertEqual(await self.execute(bad,decision("blocked")),"partial")
        self.assertEqual([c["phase"] for c in self.job.data["model_calls"]].count("verification"),1)

    async def test_all_requested_formats_before_output(self):
        class Formats(Replay):
            async def act(self,d,state):
                if d.action=="extract" and d.value=="links":
                    return [["Home",URL]]
                return await super().act(d,state)
        job=Job(Task(url=URL,task="Extract page text and links. Explain the purpose of this page."),False)
        ask=AsyncMock(side_effect=[decision("extract","text"),decision("extract","links"),
            Audit(satisfied=True,citations=[1,2],summary="Homepage with a home link.")])
        self.assertEqual(await run(job,Formats(job,None),ask),"completed")
        self.assertEqual([c["phase"] for c in job.data["model_calls"]],["planning","planning","report"])
        self.assertEqual([e["format"] for e in job.data["evidence"]],["text","links"])
