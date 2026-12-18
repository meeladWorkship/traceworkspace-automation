"""Replay an authorized local QA task in a fresh browser with the configured model."""
import asyncio
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from playwright.async_api import async_playwright
from .browser import Browser, FIXTURE_DIGESTS
from .core import Task, run


def save_trace(root, source, job, status, error=None):
    """Retain the evidence ledger after the isolated browser database goes away."""
    directory=root/"replays"
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    path=directory/(job.id+".json")
    trace=dict(job.data,source_run=source,status=status,
               verification_review=getattr(job,"verification_review",None))
    if error:
        trace["error"]=error
    with path.open("x",encoding="utf-8") as stream:
        path.chmod(0o600)
        json.dump(trace,stream,ensure_ascii=False,indent=2)
    print("Replay trace",path)
    return path


async def replay(key):
    path=Path(os.getenv("STUDIO_DATA",".studio"))/"runs.db"
    with sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True) as db:
        row=db.execute("SELECT data FROM runs WHERE id=?",(key,)).fetchone()
    if not row:
        raise ValueError("Unknown run")
    saved=json.loads(row[0])
    task=Task(**saved["task"])
    if not saved["interactive"] or task.url not in FIXTURE_DIGESTS or task.sites:
        raise ValueError("Only interactive local fixture runs without extra origins are supported")
    # Never modify the running service's database or approve a sensitive operation.
    with TemporaryDirectory() as temp:
        os.environ["STUDIO_DATA"]=temp
        from .server import Job
        job=Job(task,True)
        async def manual(message):
            raise RuntimeError("Interactive approval needed: "+message)
        job.pause=manual
        status="failed"
        error=None
        try:
            async with asyncio.timeout(task.timeout) as budget, async_playwright() as pw:
                job.deadline=budget.when()
                browser=await pw.chromium.launch()
                try:
                    context=await browser.new_context(accept_downloads=False,service_workers="block")
                    status=await run(job,Browser(job,context))
                finally:
                    await browser.close()
            if status!="completed" or job.data["pending"] or not job.data.get("review",{}).get("citations"):
                gaps=[(s["id"],s["instruction"],s["status"]) for s in job.data.get("objectives",[])
                      if s["status"] not in ("verified","completed")]
                raise RuntimeError(f"Replay {status}. Outstanding objectives {gaps or job.data.get('pending')}. "
                                   f"Last events: {job.data['logs'][-3:]}")
        except BaseException as exc:
            if isinstance(exc,TimeoutError):
                status="timed out"
            elif isinstance(exc,asyncio.CancelledError):
                status="cancelled"
            error=str(exc)[:2000] or f"{status} during {job.data.get('interrupted_phase','execution')}"
            if status=="completed":
                status="failed"
            raise
        finally:
            save_trace(path.parent,key,job,status,error)
        print(status, [e["action"] for e in job.data["evidence"]],job.data.get("pending"))

if __name__=="__main__":
    asyncio.run(replay(sys.argv[1]))
