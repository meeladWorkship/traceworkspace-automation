import asyncio, json, os, tempfile, unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace
from pydantic import ValidationError
tmp=tempfile.TemporaryDirectory()
os.environ["STUDIO_DATA"]=tmp.name
from . import server
from .core import Task, Decision, Audit, run
from .browser import Browser
from .server import Job

URL="http://127.0.0.1:8765/"
sample=dict(url=URL,instructions="Find the section")
def decision(action,value="",target=""):
    return Decision(action=action,target=target,value=value,reason="test")

class Field:
    def as_element(self):return self
    async def is_visible(self):return True
    async def input_value(self):return self.value
    async def fill(self,value):self.value=value
    async def click(self):self.page.text+="\nResults "+self.page.field.value
    async def wait_for(self,state):pass

class Page:
    url=URL
    def __init__(self):
        self.text="Homepage"
        self.field=Field()
        self.field.value=""
        self.button=Field()
        self.button.page=self
    async def evaluate_handle(self,js,key):
        return self.field if key=="1" else self.button
    def get_by_text(self,*a,**kw):return SimpleNamespace(first=Field())
    def locator(self,s):return self
    async def inner_text(self):return self.text

class Simulation(Browser):
    async def start(self):self.page=Page()
    async def observe(self):
        return dict(url=URL,elements=[dict(id="1",label="Query",value=self.page.field.value),
            dict(id="2",label="Submit")],text=self.page.text)
    async def capture(self,label):self.job.save_image(label,b"jpeg");return b"jpeg"

async def scenario(job,steps):
    queue=iter(steps)
    async def ask(model,prompt,data,schema,image):
        result=next(queue)
        assert isinstance(result,schema)
        return result
    return await run(job,Simulation(job,None),ask)

async def http(path,method="GET",data=None,token=True,bearer=None,*,extra_headers=(),include_headers=False,scheme="http"):
    path,_,query=path.partition("?")
    headers=[(b"host",b"127.0.0.1:8000"),(b"content-type",b"application/json")]
    if token:headers.append((b"x-studio",b"1"))
    if bearer:headers.append((b"authorization",f"Bearer {bearer}".encode()))
    headers.extend(extra_headers)
    scope=dict(type="http",method=method,path=path,scheme=scheme,query_string=query.encode(),
        headers=headers,http_version="1.1",server=("127.0.0.1",8000),asgi={"version":"3.0","spec_version":"2.4"})
    events=[]
    sent=False
    async def receive():
        nonlocal sent
        if sent:await asyncio.Event().wait()
        sent=True
        return dict(type="http.request",body=json.dumps(data).encode())
    async def send(event):events.append(event)
    async def tick():
        # Keep selector responsive to thread completions in restricted runners.
        while True:await asyncio.sleep(.01)
    timer=asyncio.create_task(tick())
    try:await asyncio.wait_for(server.app(scope,receive,send),3)
    finally:timer.cancel()
    body=b"".join(e.get("body",b"") for e in events)
    result=events[0]["status"],json.loads(body) if body.startswith((b"{",b"[")) else body
    return (*result, dict(events[0]["headers"])) if include_headers else result

class Tests(unittest.IsolatedAsyncioTestCase):
    def test_validation(self):
        for bad in [dict(url=URL),dict(url="file:///tmp",task="x"),dict(**sample,max_steps=100),dict(**sample,model="unknown")]:
            with self.assertRaises(ValidationError):Task(**bad)
        with self.assertRaises(ValidationError):decision("script")
        self.assertIn("Browser Automation Test",Path("fixtures/index.html").read_text())

    async def test_qa(self):
        job=Job(Task(**sample,query="Cedar",expected=["Results Cedar"]),True)
        async def approve(message):job.log(message)
        job.pause=approve
        result=await scenario(job,[decision("fill","Cedar","9"),decision("fill","Cedar","1"),
            decision("click","","2"),decision("verify","Results Cedar"),
            Audit(satisfied=True,citations=[1,2],summary="Verified")])
        self.assertEqual(result,"completed")
        self.assertTrue(any("Missing" in l for _,l in job.data["logs"]))
        self.assertEqual(job.data["evidence"][-1]["result"],"Results Cedar")

    async def test_read(self):
        job=Job(Task(url="https://example.org",task="Read the homepage"),False)
        result=await scenario(job,[decision("click","","2"),decision("extract","text"),
            Audit(satisfied=True,citations=[1],summary="Homepage")])
        self.assertEqual(result,"completed")
        self.assertTrue(any("authorization" in l for _,l in job.data["logs"]))

    async def test_false_finish(self):
        job=Job(Task(**sample),False)
        self.assertEqual(await scenario(job,[decision("finish")]*3),"failed")
        job=Job(Task(**sample,expected=["missing"],max_steps=2),False)
        self.assertEqual(await scenario(job,[decision("extract","text"),decision("finish")]),"partial")

    async def test_routes(self):
        for url in ["/","/app.js","/style.css"]:
            status,body=await http(url)
            self.assertEqual(status,200)
            self.assertGreater(len(body),1000)
        self.assertEqual((await http("/api/runs","POST",{}))[0],422)
        self.assertEqual((await http("/api/runs","POST",sample,False))[0],403)
        self.assertEqual((await http("/api/templates/demo","PUT",sample))[0],200)
        self.assertEqual((await http("/api/templates"))[1]["demo"]["url"],URL)

    async def test_lifecycle(self):
        async def fake(job):
            try:
                await job.pause("approve")
                await asyncio.Event().wait()
            finally:job.finish("cancelled")
        with patch.object(Job,"execute",fake):
            status,data=await http("/api/runs?interactive=true","POST",sample)
            self.assertEqual(status,200)
            key=data["id"]
            url="/api/runs/"+key
            job=server.jobs[key]
            self.assertTrue(job.interactive)
            self.assertEqual((await http(url))[1]["status"],"paused")
            for i in range(12):job.save_image(str(i),b"jpeg")
            self.assertEqual(len(job.data["images"]),10)
            self.assertEqual((await http("/api/images/"+job.data["images"][0][0]))[1],b"jpeg")
            for action in ("resume","stop"):
                self.assertEqual((await http(url+"/"+action,"POST"))[0],200)
            self.assertEqual((await http(url))[1]["status"],"cancelled")
            self.assertIn(b"cancelled",(await http(url+"/events"))[1])
            self.assertEqual((await http("/api/runs"))[1][0]["id"],key)

    async def test_cancel_queued(self):
        with patch.object(server,"slot",asyncio.Semaphore(0)):
            key=(await http("/api/runs","POST",sample))[1]["id"]
            await http("/api/runs/"+key+"/stop","POST")
            self.assertEqual(server.lookup(key)["status"],"cancelled")

    async def test_invalid_audit(self):
        job=Job(Task(**sample,max_steps=2),False)
        steps=[decision("verify","Homepage"),
               Audit(satisfied=True,citations=[99],summary="Unsupported"),decision("blocked")]
        self.assertEqual(await scenario(job,steps),"partial")

    async def test_deadline(self):
        class Hanging:
            async def __aenter__(self):await asyncio.Event().wait()
            async def __aexit__(self,*args):pass
        job=Job(Task(**sample),False)
        job.task.timeout=.01
        server.jobs[job.id]=job
        with patch.object(server,"async_playwright",Hanging):
            await job.execute()
        self.assertEqual(server.lookup(job.id)["status"],"timed out")

    async def test_network_policy(self):
        from unittest.mock import AsyncMock
        b=Browser(Job(Task(**sample),False),None)
        for url,method in [(URL,"GET"),("https://example.com","POST"),("http://localhost:8000","GET")]:
            route=SimpleNamespace(request=SimpleNamespace(url=url,method=method),abort=AsyncMock(),continue_=AsyncMock())
            with patch.object(asyncio.get_running_loop(),"getaddrinfo",AsyncMock(return_value=[(0,0,0,0,("127.0.0.1",8765))])):
                await b.route(route)
            route.abort.assert_awaited_once()
            route.continue_.assert_not_awaited()

    async def test_browser_timing_excludes_operator(self):
        job=Job(Task(**sample,max_steps=1),True)
        task=asyncio.create_task(scenario(job,[decision("click","","2")]))
        await asyncio.sleep(.03)
        self.assertEqual(job.data["status"],"paused")
        job.gate.set()
        await task
        self.assertGreater(job.data["approval_ms"],job.data["browser_ms"])
