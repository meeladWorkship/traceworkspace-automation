from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from .browser import Browser
from .core import Task, requested_artifacts, run
from .ledger import Objectives
from .progression import directives
from .test_studio import Job, URL, decision
from .workflow import ConditionChanged, condition_met


CONTINUE = dict(id="1", label="Continue", tag="button", role="button")


class Fixture:
    def __init__(self, job, elements, fail_screenshot=False):
        self.job = job
        self.elements = elements
        self.fail_screenshot = fail_screenshot
        self.actions = []

    async def start(self):
        pass

    async def observe(self):
        return dict(url=URL, active=0, tabs=[URL], text="Ready", links=[],
                    elements=list(self.elements), scroll=0, scrollMax=0)

    async def capture(self, label):
        if self.fail_screenshot and label.endswith("screenshot"):
            return None
        self.job.save_image(label, b"fixture")
        return b"fixture"

    async def act(self, action, state):
        self.actions.append(action.action)
        if action.action == "click":
            self.elements = [element for element in self.elements if element["id"] != action.target]
        return "done"


class Conditions(IsolatedAsyncioTestCase):
    def test_parser_keeps_literals_and_excludes_guarded_artifacts(self):
        task = Task(url=URL, instructions='Enter "optional if present" into the Query field. '
                    'Take an optional screenshot if the expanded panel appears. '
                    'If the Continue button is visible then click it otherwise extract text.')
        objectives = Objectives(task)
        self.assertEqual(objectives.checks, [("fill", "optional if present"), ("screenshot", ""),
                                             ("click", "continue"), ("extract", "text")])
        self.assertEqual(list(objectives.guards), [1, 2, 3])
        self.assertEqual(requested_artifacts(task), set())
        self.assertFalse(objectives.errors)

    def test_dropdown_binding_carries_name_to_both_branches(self):
        task=Task(url=URL,instructions="If Small is available in the size dropdown, choose Small; "
                                       "otherwise select Large.")
        objectives=Objectives(task)
        self.assertFalse(objectives.errors)
        self.assertEqual(list(objectives.arguments.values()),[("Small","size"),("Large","size")])
        option=objectives.guards[0][1][1]
        select=dict(tag="select",name="size",label="Size",options=["Small","Large"],
                    enabledOptions=["Large"])
        self.assertFalse(condition_met(option,{"elements":[select]}))
        self.assertTrue(condition_met(option,{"elements":[{**select,"enabledOptions":["Small","Large"]}]}))
        self.assertIsNone(condition_met(option,{"elements":[select,select]}))
        self.assertIsNone(condition_met(option,{"elements":[{**select,"optionsTruncated":True}]}))

    def test_coordinated_negation_and_positive_boundaries(self):
        for instructions in (
            "Do not submit forms, click advertisements, register accounts or modify website data. Take a screenshot.",
            "Never click advertisements and register accounts, then take a screenshot.",
            "Do not click advertisements but take a screenshot.",
        ):
            with self.subTest(instructions=instructions):
                objectives = Objectives(Task(url=URL, instructions=instructions))
                self.assertEqual(objectives.checks, [("screenshot","")])
        parsed = list(directives({"instructions": "Open Docs. Do not click or download anything, "
                                                   "click the Signup link or submit forms. Visit Help."}))
        self.assertEqual([target for _,target,_ in parsed], ["Docs","Help"])

    async def execute(self, instructions, elements=(), fail_screenshot=False):
        job = Job(Task(url=URL, instructions=instructions), True)
        browser = Fixture(job, elements, fail_screenshot)
        model = AsyncMock(side_effect=AssertionError("Bound conditions should not require model inference"))
        result = await run(job, browser, model)
        model.assert_not_awaited()
        return job, browser.actions, result

    async def test_absent_and_present_branches_are_exclusive(self):
        instructions = "If the Continue button is visible, click it. Otherwise take a screenshot."
        job, actions, result = await self.execute(instructions)
        self.assertEqual((actions, result), (["screenshot"], "completed"))
        self.assertEqual(job.data["objectives"][0]["status"], "skipped")
        job, actions, result = await self.execute(instructions, [CONTINUE])
        self.assertEqual((actions, result), (["click"], "completed"))
        self.assertEqual(job.data["objectives"][1]["status"], "skipped")

    async def test_condition_covers_both_clicks_in_a_conjunction(self):
        secondary = dict(id="2", label="Next", tag="button", role="button")
        job, actions, result = await self.execute(
            "If the Continue button is visible, click it and click Next. Otherwise take a screenshot.",
            [secondary],
        )
        self.assertEqual((actions, result), (["screenshot"], "completed"))
        self.assertEqual([step["status"] for step in job.data["objectives"]],
                         ["skipped", "skipped", "completed"])

    async def test_later_click_rechecks_condition_without_switching_branch(self):
        secondary = dict(id="2", label="Next", tag="button", role="button")
        job, actions, result = await self.execute(
            "If the Continue button is visible, click it and click Next. Otherwise take a screenshot.",
            [CONTINUE, secondary],
        )
        self.assertEqual((actions, result), (["click"], "completed"))
        self.assertEqual([step["status"] for step in job.data["objectives"]],
                         ["completed", "skipped", "skipped"])

    async def test_suffix_condition_and_if_possible(self):
        job, actions, result = await self.execute(
            "Click Continue only if it is present. Take a screenshot if possible.", [CONTINUE])
        self.assertEqual((actions, result), (["click", "screenshot"], "completed"))
        self.assertEqual(job.data["pending"], [])

    async def test_false_condition_on_verification_needs_no_dom_proof(self):
        _, actions, result = await self.execute(
            'If the Continue button is visible, verify that the page shows "Ready". Otherwise take a screenshot.')
        self.assertEqual((actions, result), (["screenshot"], "completed"))

    async def test_optional_screenshot_failure_and_absent_click_do_not_block(self):
        job, actions, result = await self.execute(
            "Take an optional screenshot. Click the Continue button if present.", fail_screenshot=True)
        self.assertEqual((actions, result), (["screenshot"], "completed"))
        self.assertEqual([step["status"] for step in job.data["objectives"]], ["skipped", "skipped"])
        self.assertEqual(job.data["pending"], [])

    async def test_enabled_predicate_and_unsupported_predicate(self):
        job, actions, result = await self.execute("Click the Continue button if enabled.",
                                                  [{**CONTINUE, "disabled": True}])
        self.assertEqual((actions, result), ([], "completed"))
        job, actions, result = await self.execute("Click the Continue button if it seems advisable.", [CONTINUE])
        self.assertEqual((actions, result), ([], "failed"))
        self.assertIn("Unsupported conditional instruction", str(job.data["logs"]))
        _, actions, result = await self.execute(
            "Optionally click the Continue button if it seems advisable.", [CONTINUE])
        self.assertEqual((actions, result), ([], "completed"))

    async def test_rechecks_condition_after_operator_approval(self):
        job = Job(Task(url=URL, instructions="Click Continue if the Confirm button is visible."), True)
        browser = Browser(job, SimpleNamespace(pages=[]))
        browser.page = SimpleNamespace(url=URL)
        trigger = dict(id="2", label="Confirm", tag="button", role="button")
        before = dict(url=URL, elements=[CONTINUE, trigger])
        after = dict(url=URL, elements=[CONTINUE])
        browser.observe = AsyncMock(side_effect=[before, after])
        browser.confirm = AsyncMock()
        button = SimpleNamespace(is_visible=AsyncMock(return_value=True), click=AsyncMock())
        browser.handle = AsyncMock(return_value=button)
        browser.condition_check = lambda state: trigger in state["elements"]
        with self.assertRaises(ConditionChanged):
            await browser.act(decision("click", target="1"), before)
        browser.confirm.assert_awaited_once()
        button.click.assert_not_awaited()
