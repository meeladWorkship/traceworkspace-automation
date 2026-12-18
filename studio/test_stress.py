"""Offline workflow stress cases. No network or remote inference."""
import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from .test_advanced import Context,Page,LAB
from .test_studio import Task,Job,decision,run,Audit
from .browser import Browser
from .contract import Decision
from .events import submission
from .reporting import compact_context

LONG=("Search for Red Chair using the Enter key and verify the result. "
      "Replace the search query with White Table, submit using the Search button and verify the updated result. "
      "Fill Full Name with Ada Example and Email with example@example.org. "
      "Select United Kingdom, select Business account and check Receive updates. "
      "Enter Original request in the Message field. Save Profile and verify all submitted values. "
      "Then change the country to Pakistan, switch the account type to Personal, uncheck Receive updates "
      "and replace the message with Revised request. Save Profile again and verify the updated information. "
      "Load dynamic content and wait until it appears. Open Details in New Tab, switch to that tab, "
      "extract product name, price and availability, close the details tab and return to the original tab. "
      "Scroll to the bottom and then to the top. Capture a screenshot and generate a detailed report "
      "of both searches and both profile submissions.")

class FormPage(Page):
    async def wait_for_function(self,script,arg,**kwargs):
        if self.loading:
            self.text+="\nDynamic content loaded successfully"
            self.loading=False

    async def goto(self,url,**kwargs):
        response=await super().goto(url,**kwargs)
        # Model single-select radio groups and replacement of the existing result node.
        async def radio(field,value):
            for other in self.fields[5:7]:
                other.item["checked"]=field is other and value
        for field in self.fields[5:7]:
            field.set_checked=lambda value,f=field:radio(f,value)
        async def search():
            self.event.update(fired=True,submitted=True)
            self.text=self.text.split("\nSearch result:")[0]+"\nSearch result: "+self.fields[0].item["value"]
        self.fields[1].click=search
        save=self.fields[9].click
        async def replace():
            self.text=self.text.split("\nProfile saved successfully")[0]
            await save()
        self.fields[9].click=replace
        return response

class Forms(Context):
    async def new_page(self):
        page=FormPage(self)
        self.pages.append(page)
        return page

async def grounded(model,prompt,data,schema,image):
    data=compact_context(data)
    if schema==Audit:
        ids=[e["index"] for e in data["evidence"] if e["action"]=="extract"]
        return Audit(satisfied=bool(ids),citations=ids,summary="Product details show $49 and availability.")
    if not data["alternatives"]:
        return decision("blocked")
    return Decision(**data["alternatives"][0],reason="Observed control")

class Stress(IsolatedAsyncioTestCase):
    async def workflow(self,task=LONG,limit=50,ask=grounded):
        self.job=Job(Task(url=LAB,instructions=task,max_steps=limit),True)
        self.job.pause=AsyncMock()
        self.browser=Browser(self.job,Forms())
        self.status=await run(self.job,self.browser,ask)
        return self.job.data

    async def test_long_ordered_transactions(self):
        d=await self.workflow()
        self.assertEqual(self.status,"completed",d["logs"][-5:])
        self.assertEqual(d["pending"],[])
        self.assertEqual(d["step"],30)
        self.assertEqual([e["action"] for e in d["evidence"][:6]],["fill","key","verify","fill","click","verify"])
        self.assertEqual([e["result"] for e in d["evidence"][:6] if e["action"]=="verify"],["Red Chair","White Table"])
        proofs=[e["proof"] for e in d["evidence"] if e.get("proof",{}).get("scope")=="submission"]
        first,second=[p["submitted"] for p in proofs]
        self.assertEqual((first["country"],first["account"],first["updates"]),("United Kingdom","Business","Yes"))
        self.assertEqual((second["country"],second["account"],second["message"]),("Pakistan","Personal","Revised request"))
        self.assertNotIn("updates",second)
        self.assertEqual(first["email"],second["email"])
        self.assertEqual(len(self.browser.ctx.pages),1)
        self.assertEqual(self.browser.page.url,LAB)
        self.assertEqual(self.browser.page.y,0)
        self.assertEqual(len({s["evidence_id"] for s in d["objectives"]}),30)
        self.assertTrue(all(s["status"]=="completed" for s in d["objectives"]))
        self.job.pause.assert_not_called()

    async def test_unsatisfied_budget(self):
        d=await self.workflow(limit=6)
        self.assertEqual(self.status,"partial")
        self.assertTrue(d["pending"])
        self.assertNotIn("review",d)

    async def test_medium_wrong_control_proposal(self):
        async def wrong(model,prompt,data,schema,image):
            if data.get("active_step",{}).get("action")=="select":
                return decision("check","","5")
            return await grounded(model,prompt,data,schema,image)
        d=await self.workflow("Select United Kingdom, select Business account and check Receive updates. "
            "Change the country to Pakistan, switch the account type to Personal and uncheck Receive updates.",ask=wrong)
        self.assertEqual(self.status,"completed",d["logs"][-4:])
        self.assertEqual([e["action"] for e in d["evidence"]],["select","check","check","select","check","uncheck"])

    async def test_unknown_target_no_oscillation(self):
        async def scroll(*args):return decision("scroll","down")
        d=await self.workflow("Check missing notification. Take a screenshot.",ask=scroll)
        self.assertNotEqual(self.status,"completed")
        self.assertLessEqual(len(d["evidence"]),1)
        self.assertNotIn("review",d)

    async def test_replaced_json_keeps_unchanged_fields(self):
        old={"name":"Example","choice":"A","notify":"yes"}
        changed={"name":"Example","choice":"B"}
        view=lambda obj:"Saved\n"+json.dumps(obj,indent=2)
        self.assertTrue(submission(list(changed.items()),view(old),view(changed))["verified"])
        self.assertFalse(submission(list(changed.items()),view(changed),view(changed))["verified"])

    async def test_contradiction_preflight(self):
        d=await self.workflow("Check Receive updates. Do not check Receive updates.")
        self.assertEqual(self.status,"failed")
        self.assertEqual(d["step"],0)
        self.assertFalse(self.browser.ctx.pages)

    async def test_unbound_mandatory_action(self):
        d=await self.workflow("Press an unsupported shortcut. Check Receive updates.")
        self.assertEqual(self.status,"failed")
        self.assertEqual(d["step"],0)

    async def test_reject_premature_form_fill(self):
        async def premature(*args):
            return decision("fill","Ada Example","3")
        d=await self.workflow("Search for Red Chair using Enter and verify the result. Fill Full Name with Ada Example.",ask=premature)
        self.assertEqual(self.status,"completed",d["logs"][-4:])
        self.assertEqual([a["action"] for a in d["evidence"]],["fill","key","verify","fill"])
        self.assertEqual(d["evidence"][0]["result"][1],"Red Chair")
        self.assertTrue(any(m.startswith("Replan") for _,m in d["logs"]))

    async def test_offscreen_choice_rebinds_after_scroll(self):
        from unittest.mock import patch
        from .browser import DOM,SCROLL
        original=FormPage.evaluate
        async def viewport(page,script,*args):
            if script==SCROLL and args==("down",):
                args=("bottom",)
            result=await original(page,script,*args)
            if script==DOM and not page.y:
                result["elements"]=[e for e in result["elements"] if e["tag"]!="select"]
            return result
        with patch.object(FormPage,"evaluate",viewport):
            d=await self.workflow("Select United Kingdom.")
        self.assertEqual(self.status,"completed",d["logs"][-4:])
        self.assertEqual([a["action"] for a in d["evidence"]],["scroll","select"])

    async def test_quoted_literals_survive_clause_splitting(self):
        d=await self.workflow('Fill Full Name with "Smith, Alex and Jo". Check Receive updates.')
        self.assertEqual(self.status,"completed",d["logs"][-3:])
        self.assertEqual(d["evidence"][0]["result"][1],"Smith, Alex and Jo")

    async def test_single_control_contradiction(self):
        d=await self.workflow("Click Search. Never click Search.")
        self.assertEqual(self.status,"failed")
        self.assertFalse(self.browser.ctx.pages)
