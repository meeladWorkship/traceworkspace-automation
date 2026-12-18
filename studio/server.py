import asyncio, json, os, sqlite3, time, uuid
from pathlib import Path
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse, Response
from fastapi.staticfiles import StaticFiles
from playwright.async_api import async_playwright
from .core import Task, MODELS, request, run, origin
from .browser import Browser
from .reporting import execution_report
from .qa_api import identities, router as qa_router
from .qa_store import Store
from .qa_worker import worker as qa_worker
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler

ROOT=Path(os.getenv("STUDIO_DATA",".studio"))
ROOT.mkdir(mode=0o700,exist_ok=True)
db=sqlite3.connect(ROOT/"runs.db")
db.executescript("""
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,data TEXT);
CREATE TABLE IF NOT EXISTS templates(name TEXT PRIMARY KEY,data TEXT);
CREATE TABLE IF NOT EXISTS images(id TEXT, name TEXT PRIMARY KEY, data BLOB);
UPDATE runs SET data=json_set(data,'$.status','failed','$.error','Server restarted')
WHERE json_extract(data,'$.status') IN ('running','paused','queued');
""")
jobs={}
slot=asyncio.Semaphore(1)
TERMINAL={"failed","cancelled","completed","timed out","partial"}

class Job:
    def __init__(self,task,interactive):
        self.task,self.interactive=task,interactive
        self.id=uuid.uuid4().hex
        self.gate=asyncio.Event()
        self.waited=0.0
        self.data=dict(id=self.id,task=task.model_dump(),interactive=interactive,status="queued",
            created=time.time(),logs=[],images=[],evidence=[],step=0,model_ms=0,browser_ms=0)
        self.log("Queued")

    def log(self,message):
        self.data["logs"].append([time.time(),message])
        with db:
            db.execute("INSERT OR REPLACE INTO runs VALUES(?,?)",(self.id,json.dumps(self.data)))

    def save_image(self,label,data):
        name=uuid.uuid4().hex
        images=self.data["images"]
        images.append([name,label])
        with db:
            db.execute("INSERT INTO images VALUES(?,?,?)",(self.id,name,data))
            if len(images)>10:
                db.execute("DELETE FROM images WHERE name=?",(images.pop(1)[0],))
            db.execute("DELETE FROM images WHERE rowid IN (SELECT rowid FROM images ORDER BY rowid DESC LIMIT -1 OFFSET 200)")

    async def pause(self,message):
        self.gate.clear()
        self.data.update(status="paused",prompt=message)
        self.log(message)
        start=time.monotonic()
        try:
            await self.gate.wait()
        finally:
            self.waited+=time.monotonic()-start
            self.data["approval_ms"]=round(self.waited*1000)

    async def execute(self):
        status="failed"
        try:
            async with slot:
                self.data.update(start=time.time(),status="running")
                self.log("Launching Chromium")
                async with asyncio.timeout(self.task.timeout) as budget:
                    self.deadline=budget.when()
                    async with async_playwright() as pw:
                        browser=await pw.chromium.launch(headless=not bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")))
                        try:
                            ctx=await browser.new_context(accept_downloads=False,service_workers="block")
                            status=await run(self,Browser(self,ctx))
                        finally:
                            await browser.close()
        except asyncio.CancelledError:
            status="cancelled"
        except TimeoutError:
            status="timed out"
        except Exception as exc:
            self.data["error"]=str(exc)[:600]
            self.log(self.data["error"])
        finally:
            self.finish(status)

    def finish(self,status):
        if self.id in jobs:
            jobs.pop(self.id)
            self.data.update(status=status,end=time.time(),prompt="")
            if "execution_report" not in self.data:
                self.data["execution_report"] = execution_report(self.data, status)
            self.log(status)

@asynccontextmanager
async def lifespan(app):
    app.state.qa_tokens = identities()
    app.state.qa_store = Store(ROOT / "campaigns.db")
    app.state.qa_store.provision(app.state.qa_tokens)
    scheduler = (asyncio.create_task(qa_worker(app.state.qa_store))
                 if app.state.qa_tokens and os.getenv("STUDIO_QA_EMBED_WORKER", "0") == "1" else None)
    try:
        yield
    finally:
        tasks = [j.worker for j in jobs.values()]
        if scheduler:
            tasks.append(scheduler)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        app.state.qa_store.db.close()

app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None)

@app.middleware("http")
async def local(req:Request,call_next):
    port = os.getenv("STUDIO_PORT", "8000")
    if req.headers.get("host") not in (f"localhost:{port}", f"127.0.0.1:{port}") or (
        req.method!="GET" and req.headers.get("x-studio")!="1"):
        return Response(status_code=403)
    if req.method != "GET" and req.url.path.startswith("/api/qa/"):
        source = req.headers.get("origin")
        if source and source != f"{req.url.scheme}://{req.headers['host']}":
            return Response(status_code=403)
    res=await call_next(req)
    res.headers["Content-Security-Policy"]="default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; object-src 'none'"
    res.headers["Cache-Control"]="no-store"
    return res

@app.get("/api/models")
async def models():
    try:
        names=[x["name"] for x in (await asyncio.to_thread(request,"tags"))["models"]]
        return dict(models=MODELS,available=names)
    except Exception as exc:
        return dict(models=MODELS,error=str(exc))

@app.get("/api/templates")
async def templates():
    return {k:json.loads(v) for k,v in db.execute("SELECT * FROM templates ORDER BY name")}

@app.put("/api/templates/{name}")
async def save(name:str,task:Task):
    if not 1<=len(name.strip())<=60:
        raise HTTPException(422,"Use a name of 1–60 characters")
    with db:
        db.execute("INSERT OR REPLACE INTO templates VALUES(?,?)",(name,task.model_dump_json()))
    return {"saved":name}

@app.post("/api/runs")
async def submit(task:Task, interactive:bool=False):
    if len(jobs)>=10:
        raise HTTPException(429,"Queue full. Wait for a run to finish.")
    if any(origin(u)[2] in (8000,11435,int(os.getenv("STUDIO_PORT", "8000"))) for u in [task.url,*task.sites]):
        raise HTTPException(422,"Dashboard and inference ports are reserved")
    job=Job(task,interactive)
    jobs[job.id]=job
    job.worker=asyncio.create_task(job.execute())
    job.worker.add_done_callback(lambda _: job.finish("cancelled"))
    return {"id":job.id}

@app.get("/api/runs")
async def history():
    return [dict(id=i,status=s,url=u,created=c) for i,s,u,c in db.execute(
        "SELECT id,json_extract(data,'$.status'),json_extract(data,'$.task.url'),json_extract(data,'$.created') FROM runs ORDER BY 4 DESC LIMIT 150")]

def lookup(key):
    if key in jobs:
        return jobs[key].data
    row=db.execute("SELECT data FROM runs WHERE id=?",(key,)).fetchone()
    if not row:
        raise HTTPException(404,"Unknown run")
    return json.loads(row[0])

@app.get("/api/runs/{key}")
async def report(key:str):
    return lookup(key)

@app.get("/api/runs/{key}/events")
async def events(key:str):
    lookup(key)
    async def stream():
        version=-1
        while True:
            data=lookup(key)
            if version!=len(data["logs"]):
                version=len(data["logs"])
                yield "data: "+json.dumps(data)+"\n\n"
            if data["status"] in TERMINAL:
                return
            await asyncio.sleep(.25)
    return StreamingResponse(stream(),media_type="text/event-stream")

@app.post("/api/runs/{key}/{action}")
async def control(key:str,action:str):
    job=jobs.get(key)
    if not job:
        raise HTTPException(409,"Run already ended")
    if action=="stop":
        job.worker.cancel()
    elif action=="resume" and job.data["status"]=="paused":
        job.data.update(status="running",prompt="")
        job.log("Resumed by operator")
        job.gate.set()
    else:
        raise HTTPException(409,"No matching pending action")
    return {"ok":True}

@app.get("/api/images/{name}")
async def image(name:str):
    row=db.execute("SELECT data FROM images WHERE name=?",(name,)).fetchone()
    if not row:
        raise HTTPException(404,"Screenshot expired")
    return Response(row[0],media_type="image/png" if row[0].startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg")

@app.exception_handler(RequestValidationError)
async def validation_error(req, exc):
    if req.url.path.startswith("/api/qa/"):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": [
            {"loc": item["loc"], "msg": item["msg"], "type": item["type"]} for item in exc.errors()
        ]}, status_code=422)
    return await request_validation_exception_handler(req, exc)


app.include_router(qa_router)
app.mount("/",StaticFiles(directory=Path(__file__).parent/"ui",html=True))
