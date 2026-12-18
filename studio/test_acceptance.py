"""Focused acceptance for separate processes, scheduled jobs and the live assistant."""
import asyncio
import json
import os
import socket
import sqlite3
import sys
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from .qa_store import MIGRATIONS, Store
from .qa_worker import schedule
from .test_qa import Fixture


class MigrationAcceptance(unittest.TestCase):
    def test_existing_consent_versions_retain_approval_time(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "campaigns.db"
            with patch("studio.qa_store.MIGRATIONS", MIGRATIONS[:-1]):
                old = Store(path)
            try:
                old.save("fixture", "operator", "domains", "site", {"active": True})
                old.save("fixture", "operator", "domains", "site", {"active": False})
                timestamp = old.db.execute("SELECT MIN(timestamp) FROM qa_audit").fetchone()[0]
            finally:
                old.db.close()
            for _ in range(2):
                upgraded = Store(path)
                try:
                    for version in (1, 2):
                        self.assertAlmostEqual(upgraded.document("fixture", "domains", "site", version)["approved_at"],
                                               timestamp, delta=0.00001)
                    self.assertEqual(upgraded.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                finally:
                    upgraded.db.close()


    def test_campaign_and_proxy_job_rate_limits(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"STUDIO_QA_JOB_GAP": "10"}):
            store=Store(Path(directory)/"campaigns.db")
            now=time.time()
            try:
                with store.transaction():
                    for campaign, region in (("alpha","region"),("alpha",None),("beta","region")):
                        store.enqueue("fixture","operator",campaign,{"campaign": {
                            "proxy_region":region,"url":"https://qa.invalid/","consent":"site","recipe":"check",
                            "retries":0,
                        }},now-1)
                row=store.claim("worker",1)
                self.assertEqual(row["campaign"],"alpha")
                with store.transaction():
                    store.finish(row,"completed",{},[])
                self.assertIsNone(store.claim("worker",1))
                with patch("studio.qa_store.time.time",return_value=now+11):
                    self.assertEqual(store.claim("worker",1)["campaign"],"alpha")
            finally:
                store.db.close()


    def test_recurring_schedule_coalesces_missed_intervals(self):
        origin = "http://127.0.0.1:8765"
        start = time.time()
        with TemporaryDirectory() as directory, patch.dict(os.environ, {
            "STUDIO_QA_ALLOWED_ORIGINS":origin, "STUDIO_QA_JOB_GAP":"0",
        }):
            store = Store(Path(directory)/"campaigns.db")
            try:
                store.save("fixture","operator","domains","site",{
                    "url":origin,"active":True,"expires":start+600,
                })
                store.save("fixture","operator","recipes","check",{"actions":[{"op":"html"}]})
                store.save("fixture","operator","campaigns","scheduled",{
                    "enabled":True,"start_at":start,"repeat_seconds":60,"url":origin+"/",
                    "consent":"site","recipe":"check","recipe_version":1,"retries":0,
                })
                schedule(store)
                first=store.claim("worker",1)
                self.assertEqual(first["due"],start)
                with store.transaction():
                    store.finish(first,"completed",{},[])
                with patch("studio.qa_worker.time.time",return_value=start+135):
                    schedule(store)
                    schedule(store)
                    self.assertEqual(store.db.execute("SELECT COUNT(*) FROM qa_jobs").fetchone()[0],2)
                    self.assertEqual(store.db.execute("SELECT due FROM qa_cursors").fetchone()[0],start+180)
            finally:
                store.db.close()


class SearchFixture(Fixture):
    def do_GET(self):
        if self.path not in ("/serp", "/owned"):
            return super().do_GET()
        body = (b'<html lang="fr"><main><h1>Test search results</h1>'
                b'<a href="/owned">Approved fixture result</a></main></html>'
                if self.path=="/serp" else b'<html lang="fr"><main><h1>Owned landing</h1></main></html>')
        self.send_response(200)
        self.send_header("Content-Type","text/html;charset=utf-8")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class DeploymentAcceptance(unittest.IsolatedAsyncioTestCase):
    async def start_process(self, *arguments, expected_codes=(0, -15)):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", *arguments, env=self.env,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )

        async def stop():
            if process.returncode is None:
                process.terminate()
            _, errors = await asyncio.wait_for(process.communicate(), 10)
            if process.returncode not in expected_codes:
                self.fail(errors.decode(errors="replace")[-2000:])

        self.addAsyncCleanup(stop)
        return process

    async def request(self, path, method="GET", data=None, token="fixture", expected=200):
        def exchange():
            headers = {"Authorization": "Bearer " + self.tokens[token], "X-Studio": "1",
                       "Content-Type": "application/json"}
            req = Request(self.base + "/api/qa" + path, headers=headers, method=method,
                          data=json.dumps(data).encode() if data is not None else None)
            try:
                response = urlopen(req, timeout=100 if path=="/assistant" else 3)
            except HTTPError as error:
                response = error
            with response:
                return response.status, json.loads(response.read())
        code, result = await asyncio.to_thread(exchange)
        self.assertEqual(code, expected, result)
        return result

    async def until(self, check, timeout=15):
        async with asyncio.timeout(timeout):
            while True:
                if outcome:=await check():
                    return outcome
                await asyncio.sleep(0.15)

    async def test_scheduled_worker_reporting_and_integrity(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        fixture = ThreadingHTTPServer(("127.0.0.1", 0), SearchFixture)
        threading.Thread(target=fixture.serve_forever, daemon=True).start()
        self.addCleanup(fixture.server_close)
        self.addCleanup(fixture.shutdown)
        origin = f"http://127.0.0.1:{fixture.server_port}"
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        self.base = f"http://127.0.0.1:{port}"
        self.tokens = {"fixture": "a"*40, "other": "b"*40}
        self.env = dict(os.environ, STUDIO_DATA=temp.name, STUDIO_PORT=str(port),
                        STUDIO_QA_ALLOWED_ORIGINS=origin, STUDIO_QA_EMBED_WORKER="0",
                        STUDIO_QA_CONCURRENCY="1", STUDIO_QA_REQUEST_GAP="0",
                        STUDIO_QA_TOKENS=json.dumps({f"{key}/operator": value
                                                    for key,value in self.tokens.items()}))
        await self.start_process("uvicorn", "studio.server:app", "--host", "127.0.0.1",
                                 "--port", str(port), "--log-level", "warning")

        async def started():
            try:
                return await self.request("/health", expected=503)
            except OSError:
                return None

        self.assertFalse((await self.until(started))["ready"])
        await self.request("/health", token="other", expected=503)
        consent = {"url": origin, "authorization": "Loopback QA fixture",
                   "expires": time.time()+600, "owner_email": "fixtures@example.invalid"}
        await self.request("/documents/domains/site", "PUT", consent)
        approved = await self.request("/documents/domains/site")
        self.assertGreaterEqual(approved["approved_at"], time.time()-10)
        await self.request("/documents/domains/site", token="other", expected=404)
        recipe = {"actions": [
            {"op": "text", "selector": "h1", "value": "Test search results"},
            {"op": "click", "selector": 'a[href="/owned"]'},
            {"op": "text", "selector": "h1", "value": "Owned landing"},
            {"op": "extract", "selector": "h1"},
        ]}
        await self.request("/documents/recipes/check", "PUT", recipe)
        start = time.time()+3
        campaign = dict(url=origin+"/serp", keyword="fixture", locale="fr-CA", consent="site",
                        recipe="check", start_at=start, repeat_seconds=60)
        await self.request("/documents/campaigns/fixture", "PUT", campaign)
        self.assertEqual(await self.request("/jobs"), [])
        worker = await self.start_process("studio.qa_worker")

        async def scheduled():
            jobs = await self.request("/jobs")
            return jobs[0] if jobs and jobs[0]["status"]=="completed" else None

        finished = await self.until(scheduled, timeout=24)
        self.assertEqual(finished["due"], start)
        self.assertGreaterEqual(finished["result"]["started_at"], start)
        self.assertEqual(finished["result"]["inference_ms"], 0)
        self.assertEqual(finished["result"]["actions"][-1]["text"], ["Owned landing"])
        self.assertEqual(finished["result"]["localization"]["locale"], "fr-CA")
        self.assertTrue((await self.request("/health"))["ready"])
        reports = await self.request("/campaigns/fixture/reports")
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["artifacts"], ["1-final.html", "1-final.png"])
        await self.request(f'/jobs/{finished["id"]}', token="other", expected=404)

        failed_recipe = {"actions": [{"op": "text", "selector": "h1", "value": "Absent"}]}
        await self.request("/documents/recipes/check", "PUT", failed_recipe)
        await self.request("/documents/campaigns/failure", "PUT",
                           {**campaign,"start_at":None,"repeat_seconds":None})
        key=(await self.request("/campaigns/failure/enqueue","POST",expected=202))["id"]

        async def failed():
            report=await self.request(f"/jobs/{key}")
            return report if report["status"]=="failed" else None

        failure=await self.until(failed)
        self.assertEqual(failure["artifacts"], ["1-failure.html","1-failure.png"])
        self.assertIn("Expected text",failure["result"]["error"])
        line = await asyncio.wait_for(worker.stderr.readline(), 3)
        self.assertIn(f"{key} attempt 1 ended with failed".encode(), line)
        counts=await self.request("/overview")
        self.assertEqual(counts["attempts"], {"completed":1,"failed":1})
        self.assertEqual(counts["success_rate"], 0.5)
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.goto(self.base + "/campaigns.html")
                await page.locator("#qa-token").fill(self.tokens["fixture"])
                await page.get_by_role("button",name="Connect").click()
                await page.get_by_role("button",name="Run History").click()
                await page.get_by_label("Filter job status").select_option("failed")
                await expect(page.get_by_role("button",name="failure · Failed")).to_be_visible()
                await page.locator("#shell-sidebar").get_by_role("button",name="Campaigns",exact=True).click()
                await page.locator("#qa-list").get_by_role("button",name="Websites").click()
                await page.get_by_role("button",name="site · v1").click()
                body=json.loads(await page.locator("#qa-json").input_value())
                self.assertNotIn("approved_at",body)
                body["authorization"]="Renewed loopback QA permission"
                await page.locator("#qa-json").fill(json.dumps(body))
                await page.get_by_role("button",name="Save Version").click()
                await expect(page.get_by_role("button",name="site · v2")).to_be_visible()
            finally:
                await browser.close()
        self.assertIsNone(counts["proxy_measurements"])

        with sqlite3.connect(Path(temp.name)/"campaigns.db") as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("SELECT due FROM qa_cursors").fetchone()[0],start+60)
            for sql in (
                "UPDATE qa_audit SET action='tampered'",
                "DELETE FROM qa_audit",
                "INSERT OR REPLACE INTO qa_audit SELECT * FROM qa_audit",
                "INSERT OR REPLACE INTO qa_runs SELECT * FROM qa_runs",
            ):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)
        active=await self.request("/documents/domains/site")
        self.assertGreater(active["approved_at"],approved["approved_at"])
        self.assertEqual(active["authorization"], "Renewed loopback QA permission")
        await self.request("/documents/domains/site","DELETE")
        revoked=await self.request("/documents/domains/site")
        self.assertFalse(revoked["active"])
        self.assertEqual(revoked["approved_at"],active["approved_at"])

        if os.getenv("STUDIO_QA_LIVE_ASSISTANT")=="1":
            draft = await self.request("/assistant","POST",{
                "mode":"recipe","prompt":"Draft one visible assertion for the h1 element on the test fixture. "
                                         "The h1 is the only evidence required. Use the CSS selector h1."})
            self.assertEqual((await self.request("/validate","POST",draft)),draft)
            self.assertTrue(draft["actions"])
            groups = await self.request("/assistant","POST",{
                "mode":"keywords","prompt":"Group these two provided localization terms and spell both exactly: "
                                           "French billing label «facture»; Spanish logout label «salir»."})
            grouped = json.dumps(groups,ensure_ascii=False).casefold()
            self.assertTrue(groups["findings"])
            self.assertIn("facture",grouped)
            self.assertIn("salir",grouped)
            note = await self.request("/assistant","POST",{
                "mode":"report","job":finished["id"],
                "prompt":"Summarize the completed test and cite step 1. Distinguish scope gaps."})
            self.assertTrue(note["findings"])
            self.assertIn("1",json.dumps(note["findings"]))
            audit = await self.request("/audit")
            self.assertEqual(sum(entry["action"]=="assistant.generate" for entry in audit),3)
            print("Live assistant: recipe validated, both keywords grouped, report cited verified step")
        print("Separate API and worker: scheduled completion, failure evidence, audit and SQLite integrity passed")


    async def test_process_crash_recovery(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        fixture = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        threading.Thread(target=fixture.serve_forever, daemon=True).start()
        self.addCleanup(fixture.server_close)
        self.addCleanup(fixture.shutdown)
        origin = f"http://127.0.0.1:{fixture.server_port}"
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        self.base = f"http://127.0.0.1:{port}"
        self.tokens = {"fixture": "a"*40}
        self.env = dict(os.environ, STUDIO_DATA=temp.name, STUDIO_PORT=str(port),
                        STUDIO_QA_ALLOWED_ORIGINS=origin, STUDIO_QA_EMBED_WORKER="0",
                        STUDIO_QA_CONCURRENCY="1", STUDIO_QA_JOB_GAP="0", STUDIO_QA_REQUEST_GAP="0",
                        STUDIO_QA_TOKENS=json.dumps({"fixture/operator":self.tokens["fixture"]}))
        command = ("uvicorn","studio.server:app","--host","127.0.0.1","--port",str(port),"--log-level","warning")
        api = await self.start_process(*command, expected_codes=(0,-9,-15))

        async def api_ready():
            try:
                return await self.request("/health", expected=503)
            except OSError:
                return None

        await self.until(api_ready)
        await self.request("/documents/domains/site","PUT",{
            "url":origin,"authorization":"Loopback recovery fixture","expires":time.time()+180,
        })
        await self.request("/documents/recipes/wait","PUT",{
            "actions":[{"op":"wait","value":"5500","timeout_ms":8000}],
        })
        await self.request("/documents/campaigns/recovery","PUT",{
            "url":origin+"/","keyword":"recovery","locale":"en-US","recipe":"wait","consent":"site","retries":1,
        })
        key = (await self.request("/campaigns/recovery/enqueue","POST",expected=202))["id"]
        api.kill()
        await api.wait()
        api = await self.start_process(*command)
        await self.until(api_ready)
        self.assertEqual((await self.request(f"/jobs/{key}"))["status"],"queued")
        worker = await self.start_process("studio.qa_worker", expected_codes=(0,-9,-15))

        async def active():
            record=await self.request(f"/jobs/{key}")
            actions=(record.get("result") or {}).get("actions",[])
            return record if record["status"]=="running" and actions and actions[0]["state"]=="running" else None

        async def processes():
            ps = await asyncio.create_subprocess_exec("ps", "-axo", "pid=,ppid=,stat=",
                                                      stdout=asyncio.subprocess.PIPE)
            output,_ = await ps.communicate()
            return [(int(pid),int(parent),state) for pid,parent,state in
                    (line.split() for line in output.decode().splitlines() if line.strip())]

        self.assertEqual((await self.until(active))["attempt"],1)
        running = await processes()
        tree = {worker.pid}
        while children := {pid for pid,parent,_ in running if parent in tree} - tree:
            tree.update(children)
        self.assertGreater(len(tree),1)
        worker.kill()
        await worker.wait()
        recovered = await self.start_process("studio.qa_worker")
        await asyncio.sleep(.75)
        self.assertEqual((await self.request(f"/jobs/{key}"))["attempt"],1)

        async def done():
            record=await self.request(f"/jobs/{key}")
            return record if record["status"]=="completed" else None

        started=time.monotonic()
        record=await self.until(done,timeout=48)
        self.assertEqual([(run["attempt"],run["status"]) for run in record["runs"]],
                         [(1,"interrupted"),(2,"completed")])
        self.assertEqual(record["artifacts"],["2-final.html","2-final.png"])
        self.assertEqual(len(await self.request("/jobs")),1)
        audit=await self.request("/audit")
        self.assertEqual(sum(e["action"]=="job.start" and e["target"]==key for e in audit),2)
        self.assertEqual(sum(e["action"]=="job.finish" and e["target"]==key for e in audit),2)

        self.assertFalse([pid for pid,parent,state in await processes() if parent==recovered.pid and not state.startswith("Z")])
        recovered.terminate()
        self.assertEqual(await asyncio.wait_for(recovered.wait(),10),0)
        self.assertFalse([pid for pid,_,state in await processes() if pid in tree and not state.startswith("Z")])
        self.assertFalse((await self.request("/health",expected=503))["ready"])
        with sqlite3.connect(Path(temp.name)/"campaigns.db") as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(),("ok",))
        print(f"API crash preserved queued job; worker recovered in {time.monotonic()-started:.2f}s "
              "with one completed attempt and no duplicate job")
