from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from .test_studio import Task, Job, decision, run
from .browser import Browser
from .contract import read_link

SOURCE="https://example.org/"
DOCS=SOURCE+"downloads/"

def anchor(**attrs):
    return dict({"id":"15","tag":"a","role":"a","label":"Downloads","href":DOCS},**attrs)

def page(*items,rotation=0):
    return dict(url=SOURCE,active=0,tabs=[SOURCE],text=f"Slide {rotation}",scrollMax=1200+rotation,
                elements=[*items,anchor(id="99",label="Slide",href=SOURCE+str(rotation))],
                links=[e["href"] for e in items if "href" in e]+[SOURCE+str(rotation)])

class Navigation(IsolatedAsyncioTestCase):
    def browser(self,interactive=True):
        job=Job(Task(url=SOURCE,task="Visit the resource"),interactive)
        job.pause=AsyncMock()
        b=Browser(job,SimpleNamespace(pages=[]))
        b.page=SimpleNamespace(url=SOURCE)
        b.goto=AsyncMock(side_effect=lambda url:setattr(b.page,"url",url))
        b.handle=AsyncMock(return_value=SimpleNamespace(is_visible=AsyncMock(return_value=True),click=AsyncMock()))
        return b

    async def test_rotation_and_replacement_safe_get(self):
        for interactive in (False,True):
            for d in [decision("click","","15"),decision("open",DOCS),decision("new",DOCS)]:
                with self.subTest(action=d.action,interactive=interactive):
                    b=self.browser(interactive)
                    b.ctx.new_page=AsyncMock(return_value=SimpleNamespace(url="about:blank"))
                    state=page(anchor())
                    d.validate_page(state,b.job.task,interactive)
                    b.observe=AsyncMock(return_value=page(anchor(id="42"),rotation=1))
                    result=await b.act(d,state)
                    self.assertEqual(result["final"],DOCS)
                    b.goto.assert_awaited_once_with(DOCS)
                    b.handle.assert_not_called()
                    b.job.pause.assert_not_called()

    async def test_same_label_changed_destination_or_ambiguous(self):
        for fresh in (page(anchor(href=SOURCE+"delete")),page(anchor(id="2"),anchor(id="3")),
                      page(anchor(handler=True)),dict(page(anchor()),url="https://elsewhere.example/")):
            b=self.browser()
            b.observe=AsyncMock(return_value=fresh)
            with self.assertRaises(ValueError):
                await b.act(decision("click","","15"),page(anchor()))
            b.goto.assert_not_called()
            b.job.pause.assert_not_called()

    async def test_sensitive_policy(self):
        for item in (anchor(label="Delete account"),anchor(href=SOURCE+"%64elete?id=3"),
                     anchor(href=SOURCE+"?action=save"),anchor(download=True),anchor(href=SOURCE+"package.zip"),
                     anchor(handler=True),anchor(role="button"),anchor(href="javascript:void(0)"),
                     anchor(href="https://name:pass@example.org/"),anchor(href="http://localhost:8000/")):
            self.assertFalse(read_link(item))
            b=self.browser(False)
            d=decision("click","","15")
            with self.assertRaises(ValueError):
                d.validate_page(page(item),b.job.task,False)
            with self.assertRaises(ValueError):
                await b.act(d,page(item))
            b.goto.assert_not_called()
            b.handle.assert_not_called()

    async def test_sensitive_link_click_and_open_require_approval(self):
        item=anchor(href=SOURCE+"unsubscribe")
        for d in (decision("click","","15"),decision("open",item["href"])):
            b=self.browser()
            b.observe=AsyncMock(side_effect=[page(item),page(item,rotation=1)])
            await b.act(d,page(item))
            b.job.pause.assert_awaited_once()
            if d.action=="click":
                b.handle.return_value.click.assert_awaited_once()
            else:
                b.goto.assert_awaited_once_with(item["href"])

    async def test_stale_button_recovered_after_approval(self):
        item=dict(id="1",label="Confirm",tag="button",role="submit",formAction=SOURCE+"checkout")
        b=self.browser()
        b.observe=AsyncMock(side_effect=[page(item),page(dict(item,id="22"),rotation=2)])
        first=b.handle.return_value
        second=SimpleNamespace(is_visible=AsyncMock(return_value=True),click=AsyncMock())
        b.handle.side_effect=[first,second]
        await b.act(decision("click","","1"),page(item))
        b.job.pause.assert_awaited_once()
        self.assertEqual(b.handle.await_args.args[0]["id"],"22")
        first.click.assert_not_called()
        second.click.assert_awaited_once()

    async def test_changed_approved_target_stops_without_reprompt(self):
        item=anchor(href=SOURCE+"remove?id=1")
        b=self.browser()
        b.start=AsyncMock()
        b.capture=AsyncMock()
        b.observe=AsyncMock(side_effect=[page(item),page(item,rotation=1),
                                       page(anchor(href=SOURCE+"remove?id=2"),rotation=2)])
        planner=AsyncMock(return_value=decision("click","","15"))
        self.assertEqual(await run(b.job,b,planner),"failed")
        self.assertEqual(planner.await_count,1)
        b.job.pause.assert_awaited_once()
        b.handle.return_value.click.assert_not_called()
        self.assertEqual(b.job.data["actions"][0]["outcome"],"failed")

    async def test_no_cross_origin_sensitive_approval(self):
        item=anchor(href="https://elsewhere.example/approve")
        b=self.browser()
        b.observe=AsyncMock(return_value=page(item))
        for d in (decision("open",item["href"]),decision("click","","15")):
            with self.assertRaisesRegex(ValueError,"authorization"):
                await b.act(d,page(item))
        b.job.pause.assert_not_called()
        b.goto.assert_not_called()

    async def test_dynamic_text_is_not_navigation_proof(self):
        b=self.browser()
        b.observe=AsyncMock(return_value=page(anchor(),rotation=3))
        b.goto=AsyncMock()  # No actual navigation
        with self.assertRaisesRegex(ValueError,"returned to the source"):
            await b.act(decision("click","","15"),page(anchor()))
        b.job.pause.assert_not_called()
