import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from . import test_advanced as lab
from .core import Audit, run
from .reporting import compact_context
from .replay import save_trace
from .verification import capture, form_proof, local_citations


class VerificationTests(IsolatedAsyncioTestCase):
    async def replay(self,citations=(16,),hidden=False):
        fixture=lab.Advanced()
        fixture.setup_job()
        self.job=fixture.job
        self.payloads=[]
        async def ask(model,prompt,data,schema,image):
            if schema is Audit:
                self.payloads.append(compact_context(data))
                return Audit(satisfied=True,citations=list(citations),summary="The product is available for $49.")
            if hidden and data["active_step"]["scope"]=="visible":
                return lab.decision("verify",data["active_step"]["value"])
            return await fixture.planner(model,prompt,data,schema,image)
        if hidden:
            original=fixture.browser.observe
            async def clipped():
                state=await original()
                state["text"]="Current viewport only"
                return state
            fixture.browser.observe=clipped
        return await run(self.job,fixture.browser,ask)

    async def test_extraction_only_citation_with_two_independent_dom_proofs(self):
        self.assertEqual(await self.replay(hidden=True),"completed")
        self.assertEqual(len(self.payloads),1)
        self.assertEqual(self.job.data["step"],19)
        self.assertEqual(self.job.data["review"]["citations"],[3,11,16])
        self.assertEqual(self.job.verification_review["semantic"]["citations"],[16])
        # Semantic review sees only the extraction and its original ledger index.
        # Independent browser proofs remain available in the complete persisted ledger.
        self.assertEqual([fact["index"] for fact in self.payloads[0]["evidence"]], [16])
        evidence=self.job.data["evidence"]
        for index in (3,11):
            fact=evidence[index-1]
            proof=fact["proof"]
            self.assertEqual(proof["objective_id"],index)
            self.assertEqual(proof["action_id"],fact["id"])
            self.assertEqual(proof["url"],lab.LAB)
            self.assertEqual(proof["tab"],0)
            self.assertEqual(proof,self.job.data["actions"][index-1]["proof"])
        self.assertIn("Search result: Oak Desk",evidence[2]["proof"]["excerpt"])
        self.assertEqual(evidence[2]["proof"]["interaction_id"],evidence[1]["id"])
        profile=evidence[10]["proof"]
        self.assertEqual(profile["submission_id"],evidence[9]["id"])
        self.assertEqual(profile["submitted"],dict(name="Ada Sample",email="ada@example.org",
            country="United Kingdom",account="Business",updates="Yes",message="Trial message"))
        self.assertEqual(profile["expected_fields"]["country"]["requested"],"United Kingdom")
        self.assertEqual(profile["expected_fields"]["updates"]["action"],"check")
        self.assertEqual(evidence[15]["url"],lab.DETAILS)

    async def test_semantic_extraction_still_requires_a_citation(self):
        self.assertEqual(await self.replay((3,11)),"partial")
        self.assertNotIn("review",self.job.data)
        self.assertEqual(self.job.data["objectives"][15]["status"],"failed")

    async def test_input_or_wrong_tab_cannot_substitute_for_result(self):
        state=dict(url=lab.LAB,active=0)
        step=dict(action="verify",id=3,value="Oak Desk",scope="visible")
        with self.assertRaises(ValueError):
            capture(step,lab.decision("verify","Oak Desk","1"),state,state,["Input","Oak Desk"],"Oak Desk",[])
        with self.assertRaises(ValueError):
            capture(step,lab.decision("verify","Oak Desk"),state,dict(state,active=1),"Oak Desk","Oak Desk",[])
        with self.assertRaises(ValueError):
            capture(step,lab.decision("verify","Oak Desk"),state,state,"Oak Desk","Other page content",[])

    async def test_profile_must_still_match_at_verification(self):
        await self.replay()
        data=self.job.data
        text=data["evidence"][10]["proof"]["excerpt"]
        for value in ("Ada Sample","United Kingdom","Business","Yes","Trial message"):
            with self.subTest(value=value),self.assertRaises(ValueError):
                form_proof(data["actions"][:10],lab.LAB,text.replace(value,"Other"),"Profile saved successfully")
        actions=data["actions"][:10]
        actions[9]["result"]["submission"]["fields"]=[pair for pair in actions[9]["result"]["submission"]["fields"] if pair[0]!="updates"]
        with self.assertRaises(ValueError):
            form_proof(actions,lab.LAB,text,"Profile saved successfully")

    async def test_replay_diagnostics_survive_temporary_storage(self):
        await self.replay()
        with TemporaryDirectory() as tmp,patch("builtins.print"):
            path=save_trace(Path(tmp),"source",self.job,"completed")
            trace=json.loads(path.read_text())
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            self.assertEqual(trace["verification_review"]["local_citations"],[3,11])
            self.assertEqual(trace["source_run"],"source")
            self.assertEqual(trace["evidence"][10]["proof"]["scope"],"submission")
            trace["evidence"][2]["proof"]["objective_id"]=11
            self.assertEqual(local_citations(trace["objectives"],trace["evidence"]),[11])

    async def test_same_url_different_submission_tab_is_not_proof(self):
        await self.replay()
        data=self.job.data
        proof=data["evidence"][10]["proof"]
        with self.assertRaisesRegex(ValueError,"different browser tab"):
            form_proof(data["actions"][:10],lab.LAB,proof["excerpt"],proof["expected"],tab=1)
