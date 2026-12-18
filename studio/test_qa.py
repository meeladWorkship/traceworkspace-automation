import asyncio
import json
import os
import socket
import sqlite3
import sys
import threading
import time
import unittest
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

from playwright.async_api import async_playwright, expect
from pydantic import ValidationError
import uvicorn

from . import server
from .browser import DOM
from .qa_store import Store
from .qa_worker import Recipe, playwright_session, schedule, worker, worker_peak_rss
from .test_studio import http
from .visual import compare_pngs


class Fixture(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    hits = []

    def log_message(self, *_):
        pass

    def do_CONNECT(self):
        if self.path != "trace-qa.fixture.invalid:80":
            self.send_error(403)
            return
        self.send_response_only(200)
        self.end_headers()
        self.close_connection = False

    def do_GET(self):
        self.hits.append(self.path)
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/prohibited")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        font = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
        css = b"body { background: #165886; color: white; }"
        if self.path == "/layout.css?dpl=release-1" and font.is_file():
            css += b"@font-face { font-family: FixtureFont; src: url('/fixture.ttf?v=1'); } h1 { font-family: FixtureFont; }"
        assets = {
            "/layout.css?dpl=release-1": ("text/css", css),
            "/image?url=%2Fbrand.svg&w=64&q=80": (
                "image/svg+xml", b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><rect width="32" height="32" fill="gold"/></svg>'),
            "/fixtures/data?revision=2": ("application/json", b'{"title":"Hydrated app"}'),
        }
        if self.path == "/fixture.ttf?v=1" and font.is_file():
            assets[self.path] = ("font/ttf", font.read_bytes())
        if self.path in assets:
            media, body = assets[self.path]
            self.send_response(200)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/spa":
            payload = (b'<link rel="stylesheet" href="/layout.css?dpl=release-1"><h1>Loading</h1>'
                       b'<img loading="lazy" width="32" height="32" src="/image?url=%2Fbrand.svg&w=64&q=80">'
                       b"<script type='module'>setTimeout(async()=>{let r=await fetch('/fixtures/data?revision=2');"
                       b"document.querySelector('h1').textContent=(await r.json()).title}, 60)</script>")
        elif self.path == "/missing-style":
            payload = b'<link rel="stylesheet" href="/missing.css?token=secret"><h1>Fixture</h1>'
        elif self.path == "/assets.js?v=2":
            body = b"document.querySelector('h1').textContent = 'Resource ready';"
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        elif self.path == "/dependencies":
            payload = (f'<link rel="stylesheet" href="/layout.css?dpl=release-1"><h1>Loading</h1><script src="http://localhost:{self.server.server_port}/assets.js?v=2"></script>'
                       '<img src="/blocked.png?token=secret">').encode()
        elif self.path.endswith("/region"):
            payload = b'{"country":"CA"}'
        elif self.path == "/cross-origin":
            payload = (f'<main><h1>Fixture</h1><iframe src="http://localhost:{self.server.server_port}'
                       '/unapproved"></iframe></main>').encode()
        elif self.path == "/different":
            payload = b'<html lang="fr"><main style="background:red"><h1>Different</h1></main></html>'
        else:
            payload = (b'<html lang="fr"><main><h1>Fixture</h1><input value="Fake result">'
                       b'<progress tabindex="0" value="2" max="5"></progress></main></html>')
        self.send_response(200)
        self.send_header("Content-Type", "text/html;charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class DriverCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_during_driver_startup_stops_started_driver(self):
        started, ready = asyncio.Event(), asyncio.Event()
        driver = AsyncMock()

        async def start():
            started.set()
            await ready.wait()
            return driver

        async def run():
            async with playwright_session():
                self.fail("Cancelled startup must not execute work")

        with patch("studio.qa_worker.async_playwright") as manager:
            manager.return_value.start = start
            task = asyncio.create_task(run())
            await started.wait()
            task.cancel()
            ready.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        driver.stop.assert_awaited_once()


class CampaignTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fixture = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        thread = threading.Thread(target=fixture.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(fixture.server_close)
        self.addCleanup(fixture.shutdown)
        self.url = f"http://127.0.0.1:{fixture.server_port}"
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "qa.db"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        env = patch.dict(os.environ, {"STUDIO_QA_ALLOWED_ORIGINS": self.url,
                                     "STUDIO_QA_JOB_GAP": "0", "STUDIO_QA_REQUEST_GAP": "0",
                                     "STUDIO_QA_CONCURRENCY": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.tokens = {"fixture/operator": "a" * 40, "other/operator": "b" * 40}
        server.app.state.qa_tokens = self.tokens
        server.app.state.qa_store = self.store
        self.consent = {"url": self.url, "authorization": "Local test fixture",
                        "expires": time.time() + 300}
        self.campaign = {"locale": "fr-CA", "keyword": "fixture", "recipe": "results", "consent": "owned",
                         "url": self.url + "/", "device": "mobile"}
        self.actions = [
            {"op": "text", "selector": "h1", "value": "Fixture"},
            {"op": "hidden", "selector": ".absent"},
            {"op": "reload"},
            {"op": "extract", "selector": "h1"},
            {"op": "click", "selector": "button", "when_visible": "button"},
        ]

    async def api(self, path, method="GET", body=None, workspace="fixture"):
        return await http("/api/qa" + path, method, body, bearer=self.tokens.get(workspace + "/operator"))

    async def save(self, kind, name, data):
        status, result = await self.api(f"/documents/{kind}/{name}", "PUT", data)
        self.assertEqual(status, 200, result)
        return result["version"]

    async def setup_campaign(self, **options):
        await self.save("domains", "owned", self.consent)
        await self.save("recipes", "results", {"actions": self.actions})
        await self.save("campaigns", "fixture", {**self.campaign, **options})

    async def test_campaign_json_auto_management_and_read_only_limits(self):
        await self.save("domains", "owned", self.consent)
        actions = [{"op": "visible", "selector": "main"}]
        draft = {"url": self.url, "actions": actions}
        code, result = await self.api("/campaigns/validate", "POST", draft)
        self.assertEqual((code, result["valid"], result["access"], result["actions"]),
                         (200, True, "authorized", 1))
        code, _ = await self.api("/documents/campaigns/json-flow", "PUT", draft)
        self.assertEqual(code, 200)
        saved = self.store.document("fixture", "campaigns", "json-flow")
        self.assertEqual(saved["consent"], "owned")
        self.assertFalse(saved["read_only"])
        first_recipe = saved["recipe"]
        code, _ = await self.api("/documents/campaigns/json-flow-copy", "PUT", draft)
        self.assertEqual(code, 200)
        self.assertEqual(self.store.document("fixture", "campaigns", "json-flow-copy")["recipe"], first_recipe)

        site2 = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        thread2 = threading.Thread(target=site2.serve_forever, daemon=True); thread2.start()
        self.addCleanup(site2.server_close); self.addCleanup(site2.shutdown)
        public_url = f"http://127.0.0.1:{site2.server_port}"
        with patch.dict(os.environ, {"STUDIO_QA_ALLOWED_ORIGINS": self.url + "," + public_url}):
            public = {"url": public_url, "actions": actions}
            code, result = await self.api("/campaigns/validate", "POST", public)
            self.assertEqual((code, result["access"]), (200, "public read-only"))
            code, _ = await self.api("/documents/campaigns/public-read", "PUT", public)
            self.assertEqual(code, 200)
            saved = self.store.document("fixture", "campaigns", "public-read")
            self.assertTrue(saved["read_only"]); self.assertIsNone(saved["consent"])
            restricted = {**public, "actions": [{"op": "click", "selector": "button"}]}
            code, result = await self.api("/campaigns/validate", "POST", restricted)
            self.assertEqual((code, result["access"]), (200, "public read-only"))
            forbidden = {**public, "actions": [{"op": "fill", "selector": "input", "value": "private"}]}
            code, _ = await self.api("/campaigns/validate", "POST", forbidden)
            self.assertEqual(code, 422)
            authorized = {**restricted, "website_authorization": {
                "authorization": "Fixture owner approved restricted QA actions",
                "expires": time.time() + 300}}
            code, result = await self.api("/campaigns/validate", "POST", authorized)
            self.assertEqual((code, result["access"]), (200, "authorized"))
            code, _ = await self.api("/documents/campaigns/authorized-json", "PUT", authorized)
            self.assertEqual(code, 200)
            managed = self.store.document("fixture", "campaigns", "authorized-json")
            self.assertFalse(managed["read_only"])
            self.assertTrue(self.store.document("fixture", "domains", managed["consent"])["active"])

        unlisted = {"url": "https://www.python.org/", "actions": actions}
        with patch("studio.qa_api.public_url", return_value=True), \
             patch("studio.qa_worker.public_url", return_value=True):
            code, result = await self.api("/campaigns/validate", "POST", unlisted)
            self.assertEqual((code, result["access"]), (200, "public read-only"))
            code, _ = await self.api("/documents/campaigns/unlisted-public", "PUT", unlisted)
            self.assertEqual(code, 200)
            saved = self.store.document("fixture", "campaigns", "unlisted-public")
            self.assertTrue(saved["read_only"]); self.assertIsNone(saved["consent"])
            restricted = {**unlisted, "actions": [{"op": "click", "selector": "button"}]}
            code, result = await self.api("/campaigns/validate", "POST", restricted)
            self.assertEqual((code, result["access"]), (200, "public read-only"))

    async def enqueue(self):
        code, response = await self.api("/campaigns/fixture/enqueue", "POST")
        self.assertEqual(code, 202, response)
        return response["id"]

    async def wait_jobs(self, jobs, timeout=30):
        async with asyncio.timeout(timeout):
            while True:
                states = [self.store.job("fixture", key) for key in jobs]
                if all(job["status"] not in {"queued", "running"} for job in states):
                    return states
                await asyncio.sleep(0.15)

    def launch_worker(self):
        task = asyncio.create_task(worker(self.store))
        async def stop():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.addAsyncCleanup(stop)
        return task

    async def test_chromium_api_and_isolation(self):
        await self.setup_campaign()
        key = await self.enqueue()
        self.assertEqual((await self.api("/jobs/" + key, workspace="other"))[0], 404)
        self.assertEqual((await self.api("/overview", workspace="unknown"))[0], 401)
        self.launch_worker()
        job, = await self.wait_jobs([key])
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(job["result"]["localization"]["locale"], "fr-CA")
        self.assertEqual(job["result"]["actions"][3]["text"], ["Fixture"])
        self.assertEqual(job["result"]["actions"][4]["state"], "skipped")
        status, result = await self.api("/jobs/" + key + "/events")
        self.assertEqual(status, 200)
        self.assertIn(b'"status": "completed"', result)
        _, result = await self.api("/jobs/" + key)
        for name in result["artifacts"]:
            code, artifact = await self.api(f"/jobs/{key}/artifacts/{name}")
            self.assertEqual(code, 200)
            if name.endswith(".html"):
                self.assertNotIn(b"Fake result", artifact)
            else:
                self.assertTrue(artifact.startswith(b"\x89PNG"))
        self.assertEqual(len(result["artifacts"]), 2)

    async def test_firefox(self):
        async with async_playwright() as pw:
            if not Path(pw.firefox.executable_path).is_file():
                self.skipTest("Playwright Firefox build unavailable")
        await self.setup_campaign(browser="firefox")
        key = await self.enqueue()
        self.launch_worker()
        job, = await self.wait_jobs([key])
        self.assertEqual(job["status"], "completed", job)

    async def test_scheduling_versions_cancel_restart_and_audit(self):
        await self.setup_campaign(start_at=time.time() - 1, retries=1)
        self.assertEqual(await self.save("recipes", "results", {"actions": [{"op": "html"}]}), 2)
        await self.save("campaigns", "fixture", {**self.campaign, "start_at": time.time() - 1,
                                                "retries": 1, "recipe_version": 1})
        schedule(self.store)
        schedule(self.store)
        jobs = self.store.db.execute("SELECT id,body FROM qa_jobs").fetchall()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(json.loads(jobs[0]["body"])["recipe"]["version"], 1)
        row = self.store.claim("stale-worker", 1)
        self.store.db.execute("UPDATE qa_jobs SET lease=0 WHERE id=?", (row["id"],))
        reopened = Store(self.path)
        try:
            self.assertIsNone(reopened.claim("new-worker", 1))
            self.assertEqual(reopened.job("fixture", row["id"])["status"], "queued")
            self.assertEqual(reopened.db.execute("SELECT status FROM qa_runs").fetchone()[0], "interrupted")
            with self.assertRaises(sqlite3.IntegrityError):
                reopened.db.execute("DELETE FROM qa_audit")
        finally:
            reopened.db.close()
        self.assertEqual((await self.api(f'/jobs/{row["id"]}/cancel', "POST"))[0], 200)
        self.assertEqual(self.store.job("fixture", row["id"])["status"], "cancelled")

    async def test_schedule_waits_for_workspace_queue_capacity(self):
        await self.setup_campaign()
        pending = await self.enqueue()
        await self.save("campaigns", "scheduled", {**self.campaign, "start_at": time.time()-1})
        with patch("studio.qa_store.MAX_PENDING", 1):
            self.assertEqual((await self.api("/campaigns/fixture/enqueue", "POST"))[0], 429)
            schedule(self.store)
            self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM qa_cursors").fetchone()[0], 0)
            self.assertEqual((await self.api(f"/jobs/{pending}/cancel", "POST"))[0], 200)
            schedule(self.store)
            schedule(self.store)
            self.assertEqual(self.store.db.execute(
                "SELECT COUNT(*) FROM qa_jobs WHERE campaign='scheduled'"
            ).fetchone()[0], 1)

    async def test_authorized_static_dependency_and_optional_query_denial(self):
        cdn = self.url.replace("127.0.0.1", "localhost")
        with patch.dict(os.environ, {"STUDIO_QA_ALLOWED_ORIGINS": f"{self.url},{cdn}"}):
            self.consent["resource_origins"] = [cdn]
            self.actions = [{"op":"text", "selector":"h1", "value":"Resource ready"}]
            await self.setup_campaign(url=self.url+"/dependencies")
            key = await self.enqueue()
            self.launch_worker()
            result, = await self.wait_jobs([key])
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(result["result"]["rendering"], "degraded")
            self.assertEqual(result["result"]["blocked_resources"], {"image":1})
            self.assertIn("/assets.js?v=2", Fixture.hits)
            self.assertNotIn("/blocked.png?token=secret", Fixture.hits)

    async def test_spa_snapshot_matches_reference_after_dependencies_settle(self):
        self.consent["resource_rules"] = [{
            "origin": self.url, "path_prefix": "/fixtures/data", "kinds": ["fetch"],
            "query_keys": ["revision"], "required": True,
        }]
        self.actions = [{"op": "visible", "selector": "h1"}]
        await self.setup_campaign(url=self.url+"/spa")
        key = await self.enqueue()
        self.launch_worker()
        result, = await self.wait_jobs([key])
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["result"]["rendering"], "normal")
        checks = result["result"]["rendering_checks"]
        self.assertGreater(checks["applied_stylesheets"], 0)
        self.assertGreater(checks["decoded_images"], 0)
        if Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf").is_file():
            self.assertGreater(checks["loaded_web_fonts"], 0)
        actual = self.store.db.execute("SELECT data FROM qa_artifacts WHERE job=? AND name='1-final.png'", (key,)).fetchone()[0]
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            try:
                context = await browser.new_context(viewport={"width":390,"height":844}, has_touch=True, locale="fr-CA")
                page = await context.new_page()
                await page.goto(self.url+"/spa")
                await expect(page.locator("h1")).to_have_text("Hydrated app")
                self.assertEqual(await page.locator("body").evaluate("el => getComputedStyle(el).backgroundColor"), "rgb(22, 88, 134)")
                self.assertGreater(await page.locator("img").evaluate("async el => { await el.decode(); return el.naturalWidth }"), 0)
                await page.evaluate("async () => { await document.fonts.ready; }")
                expected = await page.screenshot(animations="disabled", caret="hide", scale="css")
                self.assertEqual(await compare_pngs(context, expected, actual), 0)
            finally:
                await browser.close()

    async def test_blocked_stylesheet_fails_visual_qa(self):
        self.actions = [{"op":"visible","selector":"h1"}]
        await self.setup_campaign(url=self.url+"/missing-style")
        key = await self.enqueue()
        self.launch_worker()
        result, = await self.wait_jobs([key])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["result"]["rendering"], "failed")
        self.assertEqual(result["result"]["critical_resources"], {"stylesheet":1})
        self.assertNotIn("/missing.css?token=secret", Fixture.hits)
        self.assertIsNone(self.store.db.execute(
            "SELECT 1 FROM qa_artifacts WHERE job=? AND name='1-final.png'", (key,)
        ).fetchone())

    async def test_cross_origin_subrequest_has_no_traffic_or_captures(self):
        await self.setup_campaign(url=self.url+"/cross-origin")
        key = await self.enqueue()
        self.launch_worker()
        result, = await self.wait_jobs([key])
        self.assertEqual(result["status"], "failed", result)
        self.assertNotIn("/unapproved", Fixture.hits)
        _, report = await self.api(f"/jobs/{key}")
        self.assertEqual(report["artifacts"], [])
        self.assertIn("No approved capture", report["result"]["artifacts_unavailable"])

    async def test_redirect_retry_revocation_and_timeout(self):
        await self.setup_campaign(url=self.url + "/redirect", retries=1)
        blocked = await self.enqueue()
        await self.save("recipes", "results", {"actions": [{"op": "wait", "value": "5000", "timeout_ms": 8000}]})
        await self.save("campaigns", "fixture", {**self.campaign, "timeout": 2})
        timed = await self.enqueue()
        self.launch_worker()
        timed_job, blocked_job = await self.wait_jobs([timed, blocked])
        self.assertEqual(timed_job["status"], "timed_out", timed_job)
        self.assertEqual(blocked_job["status"], "failed", blocked_job)
        self.assertEqual(blocked_job["attempt"], 2)
        self.assertNotIn("/prohibited", Fixture.hits)
        revoked = await self.enqueue()
        await self.save("domains", "owned", {**self.consent, "active": False})
        error, = await self.wait_jobs([revoked])
        self.assertEqual(error["status"], "failed", error)

    async def test_proxy_region_and_visual_difference(self):
        proxied = "http://trace-qa.fixture.invalid"
        config = self.path.with_name("profiles.json")
        config.write_text(json.dumps({"ca": {"server": self.url, "username": "operator",
            "password": "fixture-only-password", "check_url": proxied + "/region", "country": "CA"}}))
        config.chmod(0o600)
        with patch.dict(os.environ, {
            "STUDIO_QA_ALLOWED_ORIGINS": ",".join([self.url, proxied]),
            "STUDIO_QA_PROXIES_FILE": str(config),
        }):
            _, settings = await self.api("/settings")
            self.assertEqual(settings["proxy_profiles"], ["ca"])
            self.assertNotIn("fixture-only-password", json.dumps(settings))
            self.assertNotIn(self.url, json.dumps(settings))
            self.consent["url"] = proxied
            self.actions = [{"op": "screenshot"}, {"op": "compare", "value": "1"}]
            await self.setup_campaign(url=proxied + "/", proxy_region="ca")
            good = await self.enqueue()
            self.launch_worker()
            ok, = await self.wait_jobs([good])
            self.assertEqual(ok["status"], "completed", ok)
            self.assertEqual(ok["result"]["actions"][1]["changed_pixel_ratio"], 0)
            self.assertEqual(ok["result"]["proxy"]["country"], "CA")
            self.assertNotIn("fixture-only-password", json.dumps(ok))
        self.consent["url"] = self.url
        self.actions = [{"op": "screenshot"}, {"op": "open", "value": self.url + "/different"},
                        {"op": "compare", "value": "1"}]
        await self.setup_campaign()
        bad = await self.enqueue()
        failed, = await self.wait_jobs([bad])
        self.assertEqual(failed["status"], "failed", failed)
        self.assertGreater(failed["result"]["actions"][2]["changed_pixel_ratio"], 0)

    async def test_dashboard_to_worker(self):
        await self.setup_campaign()
        self.launch_worker()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            app = uvicorn.Server(uvicorn.Config(server.app, lifespan="off", log_level="error"))
            app.capture_signals = nullcontext
            with patch.dict(os.environ, {"STUDIO_PORT": str(port)}):
                task = asyncio.create_task(app.serve(sockets=[listener]))
                try:
                    async with asyncio.timeout(180 if os.getenv("STUDIO_QA_LIVE_ASSISTANT") == "1" else 48), async_playwright() as pw:
                        while not app.started:
                            await asyncio.sleep(0.05)
                        browser = await pw.chromium.launch()
                        try:
                            page = await browser.new_page(viewport={"width": 1440, "height": 960})
                            page.set_default_timeout(8000)
                            await page.goto(f"http://127.0.0.1:{port}/campaigns.html")
                            await page.locator("#qa-token").fill("invalid-token")
                            await page.get_by_role("button", name="Connect").click()
                            await page.get_by_role("status").filter(has_text="credentials required").wait_for()
                            await page.locator("#qa-token").fill(self.tokens["fixture/operator"])
                            await page.get_by_role("button", name="Connect").click()
                            await page.get_by_text("Workers online", exact=False).wait_for()
                            await page.get_by_role("button", name="Toggle dark theme").click()
                            await expect(page.locator("html")).to_have_attribute("data-theme", "dark")
                            await page.get_by_role("button", name="Proxy Settings").click()
                            await page.get_by_text("No profiles configured.").wait_for()
                            await page.get_by_role("button", name="System Status").click()
                            await page.get_by_text("Database available").wait_for()
                            await page.get_by_role("button", name="Campaigns", exact=True).click()
                            self.assertEqual(await page.locator("#shell-sidebar").get_by_role("button", name="Websites").count(), 0)
                            self.assertEqual(await page.locator("#shell-sidebar").get_by_role("button", name="Automation Templates").count(), 0)
                            await page.locator("#qa-list").get_by_role("button", name="Automation Templates").click()
                            await expect(page.locator("#qa-panel")).to_be_hidden()
                            await page.get_by_role("button", name="New", exact=True).click()
                            await page.locator("#qa-name").fill("discard-me")
                            page.once("dialog", lambda dialog: dialog.dismiss())
                            await page.get_by_role("button", name="Cancel", exact=True).click()
                            await expect(page.locator("#qa-edit")).to_be_visible()
                            page.once("dialog", lambda dialog: dialog.accept())
                            await page.get_by_role("button", name="Cancel", exact=True).click()
                            await expect(page.locator("#qa-edit")).to_be_hidden()
                            await page.get_by_role("button", name="New", exact=True).click()
                            await page.locator("#qa-name").fill("browser-check")
                            await expect(page.get_by_label("Configuration JSON")).to_be_visible()
                            await page.locator("#qa-json").fill("{")
                            await page.get_by_role("button", name="Save Version").click()
                            await expect(page.get_by_role("status")).to_contain_text("Invalid configuration JSON")
                            await expect(page.locator("#qa-edit")).to_be_visible()
                            await page.locator("#qa-json").fill('{"actions":[{"op":"html"}]}')
                            await page.get_by_role("button", name="Validate", exact=True).click()
                            await page.get_by_text("Recipe is valid.").wait_for()
                            async with page.expect_download() as recipe_download:
                                await page.get_by_role("button", name="Export JSON").click()
                            self.assertEqual((await recipe_download.value).suggested_filename, "browser-check.json")
                            await page.locator("#qa-file").set_input_files({
                                "name": "recipe.json", "mimeType": "application/json",
                                "buffer": b'{"actions":[{"op":"visible","selector":"main"}]}',
                            })
                            await page.wait_for_function("() => document.querySelector('#qa-json').value.includes('visible')")
                            await page.get_by_role("button", name="Save Version").click()
                            await page.get_by_text("Version saved.").wait_for()
                            await expect(page.locator("#qa-edit")).to_be_hidden()
                            await page.get_by_role("button", name="browser-check · v1").wait_for()
                            await page.locator("#qa-list").get_by_role("button", name="Campaigns", exact=True).click()
                            await expect(page.locator("#qa-panel")).to_be_hidden()
                            await page.get_by_role("button", name="fixture", exact=True).click()
                            await expect(page.get_by_label("Configuration JSON")).to_be_visible()
                            self.assertEqual(json.loads(await page.locator("#qa-json").input_value())["url"], self.campaign["url"])
                            await page.set_viewport_size({"width": 390, "height": 844})
                            await page.get_by_role("button", name="Toggle sidebar").click()
                            self.assertTrue(await page.evaluate("() => document.documentElement.scrollWidth === innerWidth"))
                            await page.get_by_role("button", name="Cancel", exact=True).click()
                            await expect(page.locator("#qa-panel")).to_be_hidden()
                            await page.set_viewport_size({"width": 1440, "height": 960})
                            await page.get_by_role("button", name="Toggle sidebar").click()
                            await page.get_by_label("Search campaigns").fill("missing")
                            await page.get_by_text("No campaigns match these filters.").wait_for()
                            await page.get_by_label("Search campaigns").fill("fixture")
                            await page.get_by_role("button", name="Start Automation").click()
                            await page.get_by_role("heading", name="fixture · Completed").wait_for()
                            await expect(page.get_by_alt_text("Final Screenshot")).to_be_visible()
                            await page.wait_for_function(
                                "() => document.querySelector('#qa-detail img')?.naturalWidth > 0")
                            await page.get_by_text("View saved HTML", exact=True).click()
                            await page.locator("#qa-detail pre").filter(has_text="<h1>Fixture</h1>").wait_for()
                            await expect(page.get_by_role("heading", name="Result Overview")).to_be_visible()
                            await expect(page.get_by_role("heading", name="Task-by-Task Results")).to_be_visible()
                            async with page.expect_download() as screenshot_download:
                                await page.get_by_role("link", name="Download screenshot").last.click()
                            self.assertTrue((await screenshot_download.value).suggested_filename.endswith(".png"))
                            async with page.expect_download() as readable:
                                await page.get_by_role("button", name="Download QA report").click()
                            self.assertIn("Result Overview", Path(await (await readable.value).path()).read_text())
                            await page.get_by_text("Advanced Technical Details", exact=True).click()
                            async with page.expect_download() as report_download:
                                await page.get_by_role("button", name="Export run report").click()
                            self.assertTrue((await report_download.value).suggested_filename.endswith(".json"))
                            await page.get_by_role("button", name="Screenshots & Files").click()
                            await expect(page.get_by_role("button", name="Final Screenshot")).to_be_visible()
                            await expect(page.get_by_text("Result Overview", exact=True)).to_have_count(0)
                            await page.get_by_role("button", name="Final Screenshot").click()
                            preview = page.get_by_role("dialog", name="Evidence preview")
                            await expect(preview.get_by_alt_text("Final Screenshot")).to_be_visible()
                            await preview.get_by_role("button", name="Zoom in").click()
                            self.assertEqual(await preview.locator("img").evaluate("(img) => img.style.width"), "125%")
                            await preview.get_by_role("button", name="Previous").click()
                            await preview.get_by_role("button", name="Next").click()
                            await preview.get_by_role("button", name="Close").click()
                            await page.get_by_role("button", name="List view").click()
                            await expect(page.locator(".review-file-list")).to_be_visible()
                            await page.get_by_role("button", name="Final HTML").first.click()
                            await expect(preview.locator("pre")).to_contain_text("<h1>Fixture</h1>")
                            await preview.get_by_role("button", name="Close").click()
                            async with page.expect_download() as bundle:
                                await page.get_by_role("link", name="Download All Evidence").click()
                            with ZipFile(await (await bundle.value).path()) as archive:
                                self.assertIn("1-final.png", archive.namelist())
                                self.assertIn("1-final.html", archive.namelist())
                            await page.get_by_role("link", name="View Full Report").click()
                            await expect(page.get_by_role("heading", name="fixture · QA Report")).to_be_visible()
                            report_path = page.url.split("#reports/")[1]
                            other = {"Authorization": "Bearer " + self.tokens["other/operator"]}
                            api_base = f"http://127.0.0.1:{port}/api/qa"
                            for endpoint in ("", "/evidence", "/evidence.zip", "/artifacts/1-final.png"):
                                response = await page.request.get(api_base + "/jobs/" + report_path + endpoint, headers=other)
                                self.assertEqual(response.status, 404)
                            for mode in ("reports", "evidence"):
                                response = await page.request.get(api_base + "/review?mode=" + mode, headers=other)
                                self.assertEqual((await response.json())["summary"]["total"], 0)
                            await expect(page.locator("details").filter(has=page.get_by_text(
                                "Task-by-Task Results", exact=True)).locator("ol")).to_be_hidden()
                            for label, extension in (("Export CSV", ".csv"), ("Export JSON", ".json")):
                                async with page.expect_download() as export:
                                    await page.get_by_role("button", name=label).click()
                                self.assertTrue((await export.value).suggested_filename.endswith(extension))
                            await page.get_by_role("link", name="View Evidence").click()
                            await expect(page.get_by_role("link", name="Back to Screenshots & Files")).to_be_visible()
                            screenshots = os.getenv("STUDIO_UI_SCREENSHOTS")
                            if screenshots:
                                await page.screenshot(path=str(Path(screenshots)/"evidence-dark.png"))
                            await page.set_viewport_size({"width":390,"height":844})
                            self.assertTrue(await page.evaluate("() => document.documentElement.scrollWidth === innerWidth"))
                            await page.set_viewport_size({"width":1440,"height":960})
                            await page.get_by_role("button", name="Run History").click()
                            await page.get_by_label("Filter job status").select_option("failed")
                            await page.get_by_text("No records.").wait_for()
                            await page.get_by_role("button", name="Activity Logs").click()
                            await page.get_by_role("button", name="job.finish · completed").click()
                            await page.locator("#qa-detail").get_by_text("job.finish", exact=False).wait_for()
                            await page.locator("#shell-sidebar").get_by_role("button", name="Campaigns", exact=True).click()
                            fixture_row = page.locator("#qa-list tr").filter(has_text="fixture")
                            await fixture_row.locator('summary[aria-label="More campaign actions"]').click()
                            async with page.expect_download() as campaign_report:
                                await fixture_row.get_by_role("button", name="Export Reports").click()
                            self.assertEqual((await campaign_report.value).suggested_filename, "fixture-reports.json")

                            await page.locator("#qa-list").get_by_role("button", name="Automation Templates").click()
                            await page.get_by_role("button", name="results · v1").click()
                            await page.locator("#qa-json").fill(
                                '{"actions":[{"op":"wait","value":"9000","timeout_ms":10000}]}')
                            await page.get_by_role("button", name="Save Version").click()
                            await page.get_by_role("button", name="results · v2").wait_for()
                            await page.locator("#qa-list").get_by_role("button", name="Campaigns", exact=True).click()
                            await page.get_by_role("button", name="Start Automation").click()
                            await page.get_by_role("button", name="Cancel job").click()
                            await page.get_by_role("heading", name="fixture · Cancelled").wait_for()

                            await page.locator("#shell-sidebar").get_by_role("button", name="Campaigns", exact=True).click()
                            await page.get_by_role("button", name="New Campaign").click()
                            await page.get_by_label("Campaign Name").fill("wikipedia-python-functional-test")
                            python_campaign = {
                                "url": "https://en.wikipedia.org/wiki/Python_(programming_language)",
                                "instructions": "Read the current article and extract the creator, initial release year and main features of Python. Locate and open the History section. Extract three important historical milestones. Find and open the linked Guido van Rossum article in a new tab. Extract his biography and contribution to Python. Close the new tab and return to the original article. Locate the References section, extract the first five references, scroll to the top, capture a screenshot and generate a detailed structured report with source URLs.",
                                "browser": "chromium", "device": "desktop", "locale": "en-US",
                                "proxy_region": None, "timeout": 180, "retries": 0, "enabled": True,
                            }
                            await page.get_by_label("Campaign JSON").fill(json.dumps(python_campaign))
                            recipe = Recipe.model_validate({"actions": [
                                {"op": "open", "value": "https://en.wikipedia.org/wiki/Python_(programming_language)"},
                                {"op": "extract", "selector": "body"},
                            ]})
                            if os.getenv("STUDIO_QA_LIVE_ASSISTANT") == "1":
                                await page.get_by_role("button", name="Validate", exact=True).click()
                                await expect(page.locator("#qa-state")).to_contain_text("public read-only", timeout=105000)
                                await page.get_by_role("button", name="Save Campaign").click()
                                await expect(page.locator("#qa-state")).to_contain_text("Campaign saved")
                            else:
                                with patch("studio.qa_api.infer", new=AsyncMock(return_value=recipe)) as infer_mock:
                                    with patch("studio.qa_api.public_url", return_value=True), \
                                         patch("studio.qa_worker.public_url", return_value=True):
                                        await page.get_by_role("button", name="Validate", exact=True).click()
                                        await expect(page.locator("#qa-state")).to_contain_text("public read-only")
                                        infer_mock.assert_awaited_once()
                                        await page.get_by_role("button", name="Save Campaign").click()
                                        await expect(page.locator("#qa-state")).to_contain_text("Campaign saved")
                            saved_python = self.store.document("fixture", "campaigns", "wikipedia-python-functional-test")
                            self.assertTrue(saved_python["read_only"])
                            self.assertIsNone(saved_python["consent"])
                            if os.getenv("STUDIO_QA_LIVE_ASSISTANT") == "1":
                                await page.get_by_role("button", name="Start Automation").last.click()
                                for _ in range(1200):
                                    run = self.store.db.execute(
                                        "SELECT status,result FROM qa_jobs WHERE workspace='fixture' AND campaign='wikipedia-python-functional-test' ORDER BY created DESC LIMIT 1").fetchone()
                                    if run and run["status"] in {"completed", "failed", "timed_out", "interrupted"}:
                                        break
                                    await asyncio.sleep(0.1)
                                run_result = json.loads(run["result"] or "{}")
                                recipe_row = self.store.document("fixture", "recipes", saved_python["recipe"], saved_python["recipe_version"])
                                plan = [{key: action.get(key) for key in ("op", "selector", "value") if action.get(key) is not None}
                                        for action in recipe_row["actions"][:8]]
                                self.assertEqual(run["status"], "completed",
                                    json.dumps({"error": run_result.get("error"), "failed_action": run_result.get("failed_action"),
                                                "critical_resources": run_result.get("critical_resources"),
                                                "resource_issues": run_result.get("resource_issues", [])[:8], "draft": plan}))
                                await page.get_by_role("heading", name="wikipedia-python-functional-test · Completed").wait_for()
                                await expect(page.get_by_role("heading", name="Result Overview")).to_be_visible()
                            else:
                                await page.get_by_role("button", name="Cancel", exact=True).click()
                            await page.locator("#shell-sidebar").get_by_role("button", name="Campaigns", exact=True).click()
                            await page.get_by_role("button", name="New Campaign").click()
                            await page.get_by_label("Campaign Name").fill("unified-flow")
                            flow_json = {"url": self.url, "actions": [
                                {"op": "visible", "selector": "main"}, {"op": "screenshot"}, {"op": "html"}],
                                "locale": "en-US", "browser": "chromium", "device": "desktop"}
                            await page.get_by_label("Campaign JSON").fill("{")
                            await page.get_by_role("button", name="Validate", exact=True).click()
                            await page.get_by_role("status").filter(has_text="Invalid configuration JSON").wait_for()
                            await page.get_by_label("Campaign JSON").fill(json.dumps(flow_json))
                            await page.get_by_role("button", name="Validate", exact=True).click()
                            await page.get_by_role("status").filter(has_text="3 actions · authorized").wait_for()
                            await page.get_by_role("button", name="Save Campaign").click()
                            await page.get_by_role("status").filter(has_text="Campaign saved").wait_for()
                            await page.get_by_role("button", name="Start Automation").last.click()
                            await page.get_by_role("heading", name="unified-flow · Completed").wait_for()
                            await expect(page.get_by_role("heading", name="Result Overview")).to_be_visible()
                            await expect(page.get_by_alt_text("Final Screenshot")).to_be_visible()
                            await page.get_by_text("View saved HTML", exact=True).first.wait_for()
                            await page.locator("#shell-sidebar").get_by_role("button", name="Campaigns", exact=True).click()
                            unified_row = page.locator("tr").filter(has_text="unified-flow")
                            await unified_row.get_by_text("3 / 3", exact=True).wait_for()
                            await unified_row.locator('summary[aria-label="More campaign actions"]').click()
                            await unified_row.get_by_role("button", name="Clone").click()
                            self.assertEqual(await page.get_by_label("Campaign Name").input_value(), "unified-flow-copy")
                            self.assertEqual(json.loads(await page.get_by_label("Campaign JSON").input_value())["consent"], "owned")
                            await page.get_by_role("button", name="Cancel", exact=True).click()
                            await unified_row.locator('summary[aria-label="More campaign actions"]').click()
                            await unified_row.get_by_role("button", name="Disable").click()
                            unified_row = page.locator("tr").filter(has_text="unified-flow")
                            await unified_row.locator('summary[aria-label="More campaign actions"]').click()
                            await page.locator("tr").filter(has_text="unified-flow").get_by_role("button", name="Enable").wait_for()
                            await page.locator("tr").filter(has_text="unified-flow").get_by_role("button", name="Enable").click()
                            unified_row = page.locator("tr").filter(has_text="unified-flow")
                            await unified_row.locator('summary[aria-label="More campaign actions"]').click()
                            await page.locator("tr").filter(has_text="unified-flow").get_by_role("button", name="Disable").wait_for()
                            await unified_row.locator('summary[aria-label="More campaign actions"]').click()
                            screenshots = os.getenv("STUDIO_UI_SCREENSHOTS")
                            if screenshots:
                                await page.screenshot(path=str(Path(screenshots)/"campaigns-dark.png"))
                                await page.get_by_role("button", name="Toggle dark theme").click()
                                await expect(page.locator("html")).to_have_attribute("data-theme", "light")
                                await page.screenshot(path=str(Path(screenshots)/"campaigns-light.png"))
                                await page.set_viewport_size({"width": 390, "height": 844})
                                if await page.evaluate("() => document.documentElement.dataset.sidebar === 'expanded'"):
                                    await page.get_by_role("button", name="Toggle sidebar").click()
                                await page.screenshot(path=str(Path(screenshots)/"campaigns-mobile.png"))
                                self.assertTrue(await page.evaluate("() => document.documentElement.scrollWidth === innerWidth"))
                                await page.set_viewport_size({"width": 1440, "height": 960})
                                await page.get_by_role("button", name="Toggle dark theme").click()

                            await page.get_by_role("button", name="AI Models").click()
                            await page.get_by_label("Assistant request").fill("Draft a fixture recipe")
                            draft = Recipe.model_validate({"actions": [{"op": "html"}]})
                            with patch("studio.qa_api.infer", new=AsyncMock(return_value=draft)) as model:
                                await page.get_by_role("button", name="Generate draft").click()
                                await page.get_by_text("Draft generated.").wait_for()
                                model.assert_awaited_once()
                            await page.locator("#qa-detail").get_by_text('"op": "html"', exact=False).wait_for()

                            await page.locator("#shell-sidebar").get_by_role("button", name="Campaigns", exact=True).click()
                            await page.locator("#qa-list").get_by_role("button", name="Websites").click()
                            page.once("dialog", lambda dialog: dialog.accept())
                            await page.get_by_role("button", name="Revoke").click()
                            await page.get_by_text("Website permission revoked.").wait_for()
                            await page.locator("#qa-list").get_by_role("button", name="Websites").click()
                            await expect(page.locator("#qa-panel")).to_be_hidden()
                            await page.get_by_role("button", name="New", exact=True).click()
                            await expect(page.get_by_label("Configuration JSON")).to_be_visible()
                            await page.get_by_role("button", name="Cancel", exact=True).click()
                            await expect(page.locator("#qa-panel")).to_be_hidden()
                            await page.get_by_role("button", name="owned · v2").click()
                            await expect(page.get_by_label("Configuration JSON")).to_be_visible()
                            await page.locator("#qa-json").fill(json.dumps(self.consent))
                            await page.get_by_role("button", name="Save Version").click()
                            await page.get_by_role("button", name="owned · v3").wait_for()
                            await page.locator("#qa-list").get_by_role("button", name="Campaigns", exact=True).click()
                            await expect(page.locator("#qa-edit")).to_be_hidden()
                            await page.get_by_role("button", name="New Campaign").click()
                            await page.get_by_label("Campaign Name").fill("scheduled-ui")
                            await page.get_by_label("Campaign JSON").fill(json.dumps({
                                "url": self.url, "actions": [{"op": "visible", "selector": "main"}],
                                "browser": "chromium", "device": "mobile", "locale": "fr-CA",
                                "start_at": time.time() + 1,
                            }))
                            await page.get_by_role("button", name="Validate", exact=True).click()
                            await page.get_by_role("button", name="Save Campaign").click()
                            await page.get_by_role("status").filter(has_text="Campaign saved").wait_for()
                            await page.get_by_role("button", name="Cancel", exact=True).click()
                            await page.get_by_role("button", name="scheduled-ui", exact=True).wait_for()
                            async with asyncio.timeout(12):
                                while not self.store.db.execute(
                                    "SELECT 1 FROM qa_jobs WHERE campaign='scheduled-ui' AND status='completed'"
                                ).fetchone():
                                    await asyncio.sleep(.1)
                            await page.get_by_role("button", name="Reports", exact=True).click()
                            await page.get_by_text("Success rate", exact=True).wait_for()
                            await page.get_by_role("link", name="View Report for scheduled-ui").click()
                            await page.get_by_role("heading", name="scheduled-ui · QA Report").wait_for()
                            await page.get_by_role("button", name="Logout").click()
                            await page.get_by_role("button", name="Connect").wait_for()
                            await page.get_by_role("link", name="AI Assistant").click()
                            await page.get_by_role("heading", name="AI Browser Workspace").wait_for()
                            await expect(page.locator("html")).to_have_attribute("data-theme", "dark")
                            await page.get_by_role("button", name="Toggle dark theme").click()
                            self.assertTrue(await page.evaluate("() => document.documentElement.scrollWidth === innerWidth"))
                            if screenshots:
                                await page.screenshot(path=str(Path(screenshots)/"workspace-light.png"))
                        finally:
                            await browser.close()
                finally:
                    app.should_exit = True
                    await task

    async def test_real_browser_history_and_numeric_dom(self):
        self.actions = [
            {"op": "open", "value": self.url + "/different"},
            {"op": "back"},
            {"op": "text", "selector": "h1", "value": "Fixture"},
            {"op": "forward"},
            {"op": "reload"},
            {"op": "text", "selector": "h1", "value": "Different"},
            {"op": "hidden", "selector": "input"},
            {"op": "text", "selector": "h1", "value": "Different", "when_hidden": "input"},
        ]
        await self.setup_campaign()
        key = await self.enqueue()
        self.launch_worker()
        job, = await self.wait_jobs([key])
        self.assertEqual(job["status"], "completed", job)
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content('<progress tabindex="0" value="2" max="5"></progress>')
                state = await page.evaluate(DOM, [])
                self.assertEqual(state["elements"][0]["value"], "2")
            finally:
                await browser.close()

    async def test_public_campaign_drafts_live(self):
        if os.getenv("STUDIO_QA_LIVE_ASSISTANT") != "1":
            self.skipTest("Opt-in public website and model verification")
        self.launch_worker()
        cases = [
            ("python-docs", "https://docs.python.org/3/", "Extract the page title and main content. Navigate to https://docs.python.org/3/tutorial/index.html and extract its title and visible content. Scroll to the bottom and capture a screenshot. Generate a report."),
            ("iana-reserved", "https://www.iana.org/domains/reserved", "Extract the page title and information about reserved domains. Scroll to the bottom and capture a screenshot. Generate a report."),
            ("example-public", "https://example.org/", "Extract the document title and visible page content. Scroll to the top and capture a screenshot. Generate a report."),
        ]
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            env = patch.dict(os.environ, {"STUDIO_PORT": str(port)})
            env.start()
            self.addCleanup(env.stop)
            app = uvicorn.Server(uvicorn.Config(server.app, lifespan="off", log_level="error"))
            app.capture_signals = nullcontext
            task = asyncio.create_task(app.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(420), async_playwright() as pw:
                    while not app.started:
                        await asyncio.sleep(0.05)
                    browser = await pw.chromium.launch()
                    try:
                        page = await browser.new_page()
                        await page.goto(f"http://127.0.0.1:{port}/campaigns.html")
                        await page.locator("#qa-token").fill(self.tokens["fixture/operator"])
                        await page.get_by_role("button", name="Connect").click()
                        await page.get_by_text("Workers online", exact=False).wait_for()
                        for name, url, instructions in cases:
                            with self.subTest(website=name):
                                await page.locator("#shell-sidebar").get_by_role("button", name="Campaigns", exact=True).click()
                                await page.get_by_role("button", name="New Campaign").click()
                                await page.get_by_label("Campaign Name").fill(name)
                                await page.get_by_label("Campaign JSON").fill(json.dumps({
                                    "url": url, "instructions": instructions, "timeout": 120, "retries": 0,
                                }))
                                started = time.monotonic()
                                await page.get_by_role("button", name="Save Campaign").click()
                                await expect(page.get_by_role("button", name="Save Campaign")).to_be_enabled(timeout=115000)
                                await expect(page.locator("#qa-state")).to_contain_text("Campaign saved")
                                draft_seconds = time.monotonic() - started
                                saved = self.store.document("fixture", "campaigns", name)
                                self.assertTrue(saved["read_only"])
                                self.assertIsNone(saved["consent"])
                                await page.get_by_role("button", name="Start Automation").last.click()
                                async with asyncio.timeout(125):
                                    while True:
                                        row = self.store.db.execute("SELECT id FROM qa_jobs WHERE campaign=?", (name,)).fetchone()
                                        if row:
                                            break
                                        await asyncio.sleep(0.1)
                                    job, = await self.wait_jobs([row["id"]], timeout=120)
                                result = job["result"]
                                self.assertEqual(job["status"], "completed", {"error": result.get("error"), "failed_action": result.get("failed_action"), "resource_issues": result.get("resource_issues", [])[:4]})
                                await page.get_by_role("heading", name=f"{name} · Completed").wait_for()
                                await expect(page.get_by_role("heading", name="Result Overview")).to_be_visible()
                                self.assertTrue(any(action["op"] == "extract" and action.get("text") for action in result["actions"]))
                                self.assertTrue(any(action["op"] == "screenshot" and action["state"] == "passed" for action in result["actions"]))
                                if name == "python-docs":
                                    self.assertTrue(any(action.get("url") == "https://docs.python.org/3/tutorial/index.html" for action in result["actions"]))
                                print(f"{name}: {row['id']} draft/save={draft_seconds:.1f}s browser={result['browser_ms']}ms actions={len(result['actions'])} rendering={result.get('rendering')}", flush=True)
                    finally:
                        await browser.close()
            finally:
                app.should_exit = True
                await task

    async def test_assistant_settings_and_recipe_validation(self):
        from urllib.parse import urlsplit
        from .qa_api import normalize_recipe_draft
        from .qa_worker import public_asset_query_allowed
        self.assertTrue(public_asset_query_allowed(urlsplit(
            "https://en.wikipedia.org/w/load.php?modules=site.styles%7Cext.code%7Cskins.vector.styles&only=styles&skin=vector-2022&lang=en")))
        self.assertTrue(public_asset_query_allowed(urlsplit(
            "https://en.wikipedia.org/w/index.php?title=MediaWiki:Common.js&action=raw&ctype=text/javascript")))
        self.assertTrue(public_asset_query_allowed(urlsplit(
            "https://en.wikipedia.org/w/load.php?modules=" + "a" * 1000 + "&only=scripts")))
        self.assertFalse(public_asset_query_allowed(urlsplit("https://cdn.example/style.css?token=secret")))
        normalized = normalize_recipe_draft({"actions": [
            {"op": "click", "selector": 'a[href="#History"]', "value": "open/new"},
            {"op": "extract", "selector": "main", "value": "article details"},
            {"op": "scroll", "value": "scroll to the top of the page"},
            {"op": "open", "value": "https://en.wikipedia.org/wiki/Python_(programming_language#History"},
        ]}, "Open the History section at https://en.wikipedia.org/wiki/Python_(programming_language) and scroll to the top.")
        self.assertEqual(normalized["actions"][0]["op"], "open")
        self.assertEqual(normalized["actions"][0]["value"], "https://en.wikipedia.org/wiki/Python_(programming_language)#History")
        self.assertNotIn("value", normalized["actions"][1])
        self.assertEqual(normalized["actions"][2]["value"], "top")
        self.assertEqual(normalized["actions"][3]["value"], normalized["actions"][0]["value"])
        Recipe.model_validate(normalized)
        request = {"mode": "recipe", "prompt": "Draft a fixture check",
                   "num_ctx": 4096, "num_predict": 400, "keep_alive": "0"}
        recipe = Recipe.model_validate({"actions": [{"op": "html"}]})
        with patch("studio.qa_api.infer", new=AsyncMock(return_value=recipe)) as infer:
            code, _ = await self.api("/assistant", "POST", request)
            self.assertEqual(code, 200)
            payload = json.loads(infer.call_args.kwargs["body"])
            self.assertEqual(payload["options"]["num_ctx"], 4096)
            self.assertEqual(payload["options"]["num_predict"], 400)
            self.assertEqual(payload["keep_alive"], "0")
        with self.assertRaises(ValidationError) as caught:
            Recipe.model_validate_json('{"actions":[{"op":"extract"}]}')
        with patch("studio.qa_api.infer", new=AsyncMock(side_effect=[caught.exception, recipe])) as infer:
            code, _ = await self.api("/assistant", "POST", {"mode": "recipe", "prompt": "Draft a fixture check"})
            self.assertEqual(code, 200)
            self.assertEqual(infer.await_count, 2)
            self.assertEqual(json.loads(infer.call_args_list[0].kwargs["body"])["options"]["num_predict"], 4096)
        with patch("studio.qa_api.infer", new=AsyncMock(side_effect=TimeoutError)):
            code, response = await self.api("/assistant", "POST", {"mode": "recipe", "prompt": "Draft a fixture check"})
            self.assertEqual(code, 504)
            self.assertIn("timed out", response["detail"])
        bad = {"actions": [{"op": "compare", "value": "1", "selector": "sensitive-value"}]}
        code, response = await self.api("/validate", "POST", bad)
        self.assertEqual(code, 422)
        self.assertNotIn("sensitive-value", json.dumps(response))

    async def test_stability_100_controlled_jobs(self):
        if os.getenv("STUDIO_QA_STABILITY") != "1":
            self.skipTest("Set STUDIO_QA_STABILITY=1 for the 100-browser-job test")
        self.consent["expires"] = time.time() + 900
        await self.setup_campaign()
        # Mix ordinary successes and a recoverable redirected job.
        jobs = [await self.enqueue() for _ in range(99)]
        await self.save("campaigns", "fixture", {**self.campaign, "url": self.url + "/redirect", "retries": 1})
        jobs.append(await self.enqueue())
        async def children():
            proc = await asyncio.create_subprocess_exec("ps", "-axo", "pid=,ppid=",
                                                        stdout=asyncio.subprocess.PIPE)
            stdout, _ = await proc.communicate()
            return {pid for line in stdout.splitlines() for pid, parent in [map(int, line.split())]
                    if parent == os.getpid() and pid != proc.pid}

        baseline = worker_peak_rss()
        before_pids = await children()
        async def mac_sample():
            ps, swap = await asyncio.gather(
                asyncio.create_subprocess_exec("ps", "-axo", "pid=,ppid=,rss=,comm=",
                                               stdout=asyncio.subprocess.PIPE),
                asyncio.create_subprocess_exec("sysctl", "-n", "vm.swapusage",
                                               stdout=asyncio.subprocess.PIPE),
            )
            (processes, _), (swap_usage, _) = await asyncio.gather(ps.communicate(), swap.communicate())
            if ps.returncode or swap.returncode:
                raise RuntimeError("Could not read macOS browser RSS or swap")
            descendants = {os.getpid()}
            rows = [(int(pid), int(parent), int(rss), command.lower()) for line in processes.splitlines()
                    for pid, parent, rss, command in [line.split(maxsplit=3)]]
            while True:
                next_generation = {pid for pid, parent, _, _ in rows if parent in descendants} - descendants
                if not next_generation:
                    break
                descendants.update(next_generation)
            browser_rss = sum(rss for pid, _, rss, command in rows
                              if pid in descendants and any(name in command for name in
                              (b"chrome", b"chromium", b"firefox", b"headless_shell")))
            return browser_rss * 1024, swap_usage.decode().strip()

        mac = sys.platform == "darwin"
        first = await mac_sample() if mac else None
        samples = []
        start = time.monotonic()
        self.launch_worker()
        pending = asyncio.create_task(self.wait_jobs(jobs, timeout=600 if mac else 240))
        try:
            if mac:
                while not pending.done():
                    samples.append(await mac_sample())
                    await asyncio.wait({pending}, timeout=0.5)
            results = await pending
        finally:
            if not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
        last = await mac_sample() if mac else None
        self.assertEqual([row["status"] for row in results], ["completed"] * 99 + ["failed"])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM qa_runs").fetchone()[0], 101)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM qa_artifacts").fetchone()[0], 198)
        for action, expected in (("job.enqueue", 100), ("job.start", 101), ("job.finish", 101)):
            self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM qa_audit WHERE action=?", (action,)).fetchone()[0], expected)
        self.assertEqual(await children(), before_pids)
        self.assertLess(worker_peak_rss(), 2 * 1024**3)
        if mac:
            peak = max(rss for rss, _ in samples)
            self.assertGreater(peak, 0, "No browser process was sampled")
            self.assertEqual(last[0], 0, "Browser processes remain after the workload")
            print(json.dumps({"mac_browser_peak_sampled_rss_bytes": peak, "mac_browser_samples": len(samples),
                              "mac_swap_before": first[1], "mac_swap_after": last[1],
                              "mac_swap_samples": list(dict.fromkeys(swap for _, swap in samples))}))
        print(json.dumps({"controlled_jobs": 100, "seconds": round(time.monotonic() - start, 2),
                          "worker_start_peak_rss_bytes": baseline,
                          "worker_end_peak_rss_bytes": worker_peak_rss(),
                          "remaining_worker_child_processes": len(before_pids)}))
