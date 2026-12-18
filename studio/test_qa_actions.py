"""Focused deterministic QA action, failure reporting and regression tests."""
import asyncio
import hashlib
import json
import os
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from pydantic import ValidationError

from .qa_store import Store
from .qa_worker import (
    MAX_FIXTURE_BYTES,
    QAError,
    Recipe,
    download_destination,
    fixture_root,
    resolve_fixture_file,
    snapshot,
    suggested_download_name,
    worker,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
SAMPLE = (FIXTURES / "upload-sample.txt").read_text()

# Corrected 33-action recipe for fixtures/advanced.html: selects the required
# country, verifies form state, submits the form, waits for dynamic content by
# condition, handles the popup tab, extracts, closes the tab and captures
# evidence.
ADVANCED_ACTIONS = [
    {"op": "visible", "selector": "main"},
    {"op": "fill", "selector": "#query", "value": "Wireless Keyboard"},
    {"op": "key", "selector": "#query", "value": "Enter"},
    {"op": "text", "selector": "#result", "value": "Search result: Wireless Keyboard"},
    {"op": "fill", "selector": "#query", "value": "Gaming Laptop"},
    {"op": "click", "selector": "section:first-of-type button"},
    {"op": "text", "selector": "#result", "value": "Search result: Gaming Laptop"},
    {"op": "fill", "selector": "input[name='name']", "value": "Automation Tester"},
    {"op": "fill", "selector": "input[name='email']", "value": "qa@example.com"},
    {"op": "select", "selector": "select[name='country']", "value": "United Kingdom"},
    {"op": "verify", "selector": "select[name='country']", "value": "United Kingdom"},
    {"op": "check", "selector": "input[name='account'][value='Business']"},
    {"op": "verify", "selector": "input[name='account'][value='Business']", "value": "checked"},
    {"op": "check", "selector": "input[name='updates']"},
    {"op": "verify", "selector": "input[name='updates']", "value": "checked"},
    {"op": "fill", "selector": "textarea[name='message']", "value": "Advanced campaign functional test"},
    {"op": "click", "selector": "#customerForm button"},
    {"op": "text", "selector": "#profileResult", "value": "Profile saved successfully"},
    {"op": "text", "selector": "#profileResult", "value": "Automation Tester"},
    {"op": "text", "selector": "#profileResult", "value": "United Kingdom"},
    {"op": "text", "selector": "#profileResult", "value": "Advanced campaign functional test"},
    {"op": "click", "selector": "button[onclick]"},
    {"op": "wait", "selector": "#dynamic", "value": "text:Dynamic content loaded successfully", "timeout_ms": 5000},
    {"op": "text", "selector": "#dynamic", "value": "Dynamic content loaded successfully"},
    {"op": "click", "selector": "a[target='_blank']"},
    {"op": "tab", "value": "1"},
    {"op": "extract", "selector": "body"},
    {"op": "screenshot"},
    {"op": "close"},
    {"op": "scroll", "value": "bottom"},
    {"op": "screenshot"},
    {"op": "scroll", "value": "top"},
    {"op": "html"},
]


class FixtureHandler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FIXTURES), **kwargs)

    def log_message(self, *_):
        pass


class QAActionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fixture = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        fixture.daemon_threads = True
        thread = threading.Thread(target=fixture.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(fixture.server_close)
        self.addCleanup(fixture.shutdown)
        self.url = f"http://127.0.0.1:{fixture.server_port}"
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.downloads = Path(self.temp.name) / "downloads"
        self.store = Store(Path(self.temp.name) / "qa.db")
        self.addCleanup(self.store.db.close)
        env = patch.dict(os.environ, {
            "STUDIO_QA_ALLOWED_ORIGINS": self.url,
            "STUDIO_QA_JOB_GAP": "0",
            "STUDIO_QA_REQUEST_GAP": "0",
            "STUDIO_QA_CONCURRENCY": "1",
            "STUDIO_QA_FIXTURE_DIR": str(FIXTURES),
            "STUDIO_QA_DOWNLOAD_DIR": str(self.downloads),
        })
        env.start()
        self.addCleanup(env.stop)
        self.worker = asyncio.create_task(worker(self.store))

        async def stop():
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)

        self.addAsyncCleanup(stop)

    def save_documents(self, actions, path="/controls.html", timeout=60):
        consent = {"url": self.url, "authorization": "Local test fixture",
                   "expires": time.time() + 300, "active": True}
        campaign = {
            "keyword": "fixture", "locale": "en-US", "device": "desktop",
            "browser": "chromium", "consent": "owned", "proxy_region": None,
            "recipe": "recipe", "recipe_version": None, "url": self.url + path,
            "start_at": None, "repeat_seconds": None, "enabled": True,
            "timeout": timeout, "retries": 0,
        }
        self.store.save("test", "operator", "domains", "owned", consent)
        self.store.save("test", "operator", "recipes", "recipe", {"actions": actions})
        self.store.save("test", "operator", "campaigns", "fixture", campaign)
        return snapshot(self.store, "test", campaign)

    async def run_recipe(self, actions, *, path="/controls.html", timeout=60):
        body = self.save_documents(actions, path=path, timeout=timeout)
        key = self.store.enqueue("test", "operator", "fixture", body, time.time())
        async with asyncio.timeout(40):
            while True:
                job = self.store.job("test", key)
                if job["status"] not in {"queued", "running"}:
                    return job
                await asyncio.sleep(0.05)

    def artifacts(self, key):
        return {row["name"]: row["data"] for row in self.store.db.execute(
            "SELECT name,data FROM qa_artifacts WHERE job=?", (key,))}

    async def test_corrected_33_action_recipe(self):
        self.assertEqual(len(ADVANCED_ACTIONS), 33)
        Recipe.model_validate({"actions": ADVANCED_ACTIONS})
        job = await self.run_recipe(ADVANCED_ACTIONS, path="/advanced.html", timeout=120)
        self.assertEqual(job["status"], "completed", json.dumps(job["result"], indent=2))
        result = job["result"]
        actions = result["actions"]
        self.assertEqual(len(actions), 33)
        self.assertEqual(result["action_count"], 33)
        self.assertTrue(all(entry["state"] == "passed" for entry in actions), actions)
        self.assertNotIn("error", result)
        # Country dropdown, radio and checkbox states were verified.
        self.assertEqual(actions[9]["selected"], {"label": "United Kingdom", "value": "United Kingdom"})
        self.assertEqual(actions[10]["expected"], "United Kingdom")
        self.assertEqual(actions[11]["checked"], True)
        self.assertEqual(actions[12]["expected"], True)
        self.assertEqual(actions[12]["observed"], True)
        self.assertEqual(actions[14]["observed"], True)
        # Keyboard Enter and Save Profile click prove form submission.
        self.assertTrue(actions[2]["submission"]["submitted"])
        submitted = actions[16]
        self.assertTrue(submitted["delivered"])
        self.assertTrue(submitted["submission"]["verified"])
        self.assertEqual(submitted["submission"]["fields"],
                         ["name", "email", "country", "account", "updates", "message"])
        self.assertEqual(actions[22]["observed"], "Dynamic content loaded successfully")
        self.assertEqual(actions[24]["new_tabs"][0]["url"], self.url + "/details.html")
        self.assertEqual(actions[25]["active_tab"], 1)
        self.assertEqual(actions[25]["tab_count"], 2)
        extracted = "\n".join(actions[26]["text"])
        for expected in ("Wireless Keyboard", "$49", "Available"):
            self.assertIn(expected, extracted)
        structure = actions[26]["structure"]
        self.assertTrue(any(record.get("name") == "Wireless Keyboard" and record.get("price") == "$49"
                            and record.get("availability") == "Available" for record in structure["records"]))
        self.assertEqual(structure["source"]["url"], self.url + "/details.html")
        self.assertEqual(result["inference_ms"], 0)
        print("33-action campaign", job["id"], "browser_ms", result["browser_ms"], "AI ms", result["inference_ms"],
              "peak RSS", result["worker_peak_rss_bytes"])
        self.assertEqual(actions[28]["closed_tab"], 1)
        self.assertEqual(actions[28]["active_tab"], 0)
        self.assertEqual(actions[29]["position"]["boundary"], "bottom")
        self.assertEqual(actions[31]["position"]["boundary"], "top")
        files = self.artifacts(job["id"])
        for name in ("1-28.png", "1-31.png", "1-33.html", "1-final.png", "1-final.html"):
            self.assertIn(name, files)

    async def test_controls_upload_download_and_condition_waits(self):
        actions = [
            {"op": "visible", "selector": "#prefs"},
            {"op": "select", "selector": "#country", "value": "United Kingdom"},
            {"op": "verify", "selector": "#country", "value": "United Kingdom"},
            {"op": "select", "selector": "#country", "value": "us"},
            {"op": "verify", "selector": "#country", "value": "United States"},
            {"op": "select", "selector": "#country", "value": "uk"},
            {"op": "verify", "selector": "#country", "value": "United Kingdom"},
            {"op": "check", "selector": "#plan-pro"},
            {"op": "verify", "selector": "#plan-pro", "value": "checked"},
            {"op": "verify", "selector": "#plan-basic", "value": "unchecked"},
            {"op": "check", "selector": "#news"},
            {"op": "verify", "selector": "#news", "value": "checked"},
            {"op": "uncheck", "selector": "#news"},
            {"op": "verify", "selector": "#news", "value": "unchecked"},
            {"op": "fill", "selector": "#notes", "value": "Trial note"},
            {"op": "verify", "selector": "#notes", "value": "Trial note"},
            {"op": "clear", "selector": "#notes"},
            {"op": "verify", "selector": "#notes", "value": ""},
            {"op": "fill", "selector": "#notes", "value": "Final note"},
            {"op": "key", "selector": "#kbd", "value": "Escape"},
            {"op": "text", "selector": "#keyout", "value": "Escape handled"},
            {"op": "fill", "selector": "#term", "value": "inline"},
            {"op": "key", "selector": "#term", "value": "Enter"},
            {"op": "text", "selector": "#searchout", "value": "Submitted term: inline"},
            {"op": "click", "selector": "#save"},
            {"op": "text", "selector": "#saved", "value": "Saved: uk / Pro / Final note"},
            {"op": "click", "selector": "#disable-toggle"},
            {"op": "wait", "selector": "#later", "value": "enabled", "timeout_ms": 2000},
            {"op": "click", "selector": "#later"},
            {"op": "text", "selector": "#status", "value": "Action ready"},
            {"op": "click", "selector": "#append"},
            {"op": "wait", "value": "condition:content", "timeout_ms": 3000},
            {"op": "text", "selector": "#status", "value": "New content arrived"},
            {"op": "download", "selector": "#download", "value": "nested/sample.txt"},
            {"op": "upload", "selector": "#file", "value": "upload-sample.txt"},
            {"op": "key", "selector": "#term", "value": "Tab"},
            {"op": "text", "selector": "#keyout", "value": "Go focused"},
        ]
        job = await self.run_recipe(actions)
        self.assertEqual(job["status"], "completed", job["result"])
        result = job["result"]
        self.assertEqual(len(result["actions"]), len(actions))
        self.assertTrue(all(entry["state"] == "passed" for entry in result["actions"]), result["actions"])
        self.assertTrue(result["actions"][35]["delivered"])
        self.assertEqual(result["actions"][1]["selected"], {"label": "United Kingdom", "value": "uk"})
        self.assertEqual(result["actions"][16]["cleared"], True)
        self.assertTrue(result["actions"][22]["submission"]["verified"])
        self.assertEqual(result["actions"][22]["submission"]["fields"], ["term"])
        self.assertTrue(result["actions"][24]["submission"]["verified"])
        self.assertIn("New content arrived", result["actions"][31]["text"])
        download = result["actions"][33]["download"]
        destination = self.downloads / "nested" / "sample.txt"
        self.assertEqual(destination.read_text(), SAMPLE)
        self.assertEqual(download["filename"], "nested/sample.txt")
        self.assertEqual(download["bytes"], len(SAMPLE.encode()))
        self.assertEqual(download["sha256"], hashlib.sha256(SAMPLE.encode()).hexdigest())
        upload = result["actions"][34]["upload"]
        self.assertEqual(upload["filename"], "upload-sample.txt")
        self.assertEqual(upload["bytes"], len(SAMPLE.encode()))
        serialized = json.dumps(job)
        self.assertNotIn(str(self.downloads), serialized)
        self.assertNotIn("controlled QA fixture upload and download sample", serialized)

    async def test_form_validation_failure_is_not_campaign_timeout(self):
        actions = [
            {"op": "fill", "selector": "input[name='name']", "value": "Ada Sample"},
            {"op": "click", "selector": "#customerForm button"},
        ]
        job = await self.run_recipe(actions, path="/advanced.html")
        self.assertEqual(job["status"], "failed", job)
        result = job["result"]
        self.assertNotEqual(job["status"], "timed_out")
        self.assertEqual(result["failure_category"], "browser_validation")
        self.assertEqual(result["failed_action"]["step"], 2)
        self.assertEqual(result["failed_action"]["op"], "click")
        self.assertIn("Browser form validation failed", result["error"])
        entry = result["actions"][1]
        self.assertEqual(entry["state"], "failed")
        self.assertEqual(entry["failure_category"], "browser_validation")
        self.assertIn("validation", entry["expected"].lower())
        self.assertIn("country", entry["observed"].lower())
        invalid = entry["details"]["validation_errors"]
        self.assertTrue(any(item["field"] == "country" for item in invalid), invalid)
        files = self.artifacts(job["id"])
        self.assertIn("1-failure.png", files)
        self.assertIn("1-failure.html", files)

    async def test_failure_categories_assertions_slots_and_skips(self):
        job = await self.run_recipe([
            {"op": "text", "selector": "h1", "value": "Absent"},
        ])
        self.assertEqual(job["status"], "failed")
        entry = job["result"]["actions"][0]
        self.assertEqual(entry["failure_category"], "verification")
        self.assertEqual(entry["expected"], "Absent")
        self.assertEqual(entry["observed"], "Form Controls Lab")
        self.assertIn("Expected text", job["result"]["error"])

        job = await self.run_recipe([
            {"op": "fill", "selector": "#notes", "value": "changed"},
            {"op": "verify", "selector": "#notes", "value": "expected"},
        ])
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["result"]["failure_category"], "verification")
        entry = job["result"]["actions"][1]
        self.assertEqual(entry["expected"], "expected")
        self.assertEqual(entry["observed"], "changed")

        job = await self.run_recipe([
            {"op": "click", "selector": "#missing", "timeout_ms": 300},
        ])
        self.assertEqual(job["status"], "failed")
        result = job["result"]
        self.assertEqual(result["failure_category"], "action_timeout")
        self.assertNotEqual(job["status"], "timed_out")
        self.assertIn("Action timed out after 300 ms: click", result["error"])
        self.assertEqual(result["actions"][0]["failure_category"], "action_timeout")

        job = await self.run_recipe([
            {"op": "visible", "selector": "#missing", "when_visible": "#also-missing"},
            {"op": "uncheck", "selector": "#plan-pro"},
            {"op": "tab", "value": "2", "timeout_ms": 300},
            {"op": "close"},
        ])
        self.assertEqual(job["status"], "failed")
        actions = job["result"]["actions"]
        self.assertEqual(actions[0]["state"], "skipped")
        self.assertIn("visibility condition", actions[0]["reason"])
        self.assertEqual(actions[1]["state"], "failed")
        self.assertEqual(actions[1]["failure_category"], "action_error")
        self.assertIn("Radio options cannot be unchecked", actions[1]["error"])

        # Separate campaigns isolate each remaining failure mode.
        job = await self.run_recipe([{"op": "tab", "value": "2", "timeout_ms": 300}])
        self.assertEqual(job["status"], "failed")
        entry = job["result"]["actions"][0]
        self.assertEqual(entry["failure_category"], "action_timeout")
        self.assertEqual(entry["expected"], "Tab index 2")
        self.assertEqual(entry["observed"], "1 open tab(s)")

        job = await self.run_recipe([{"op": "close"}])
        self.assertEqual(job["status"], "failed")
        entry = job["result"]["actions"][0]
        self.assertEqual(entry["failure_category"], "action_error")
        self.assertEqual(entry["error"], "Keep at least one tab open")

        job = await self.run_recipe([
            {"op": "visible", "selector": "#missing", "when_visible": "#also-missing"},
            {"op": "visible", "selector": "h1"},
        ])
        self.assertEqual(job["status"], "completed")
        self.assertEqual([entry["state"] for entry in job["result"]["actions"]], ["skipped", "passed"])

    async def test_campaign_timeout_has_own_category(self):
        job = await self.run_recipe(
            [{"op": "wait", "value": "5000", "timeout_ms": 8000}], timeout=2)
        self.assertEqual(job["status"], "timed_out", job)
        result = job["result"]
        self.assertEqual(result["failure_category"], "campaign_timeout")
        self.assertEqual(result["failed_action"]["category"], "campaign_timeout")
        self.assertEqual(result["failed_action"]["step"], 1)
        self.assertIn("Campaign timed out after 2 seconds", result["error"])
        entry = result["actions"][0]
        self.assertEqual(entry["state"], "failed")
        self.assertEqual(entry["failure_category"], "campaign_timeout")
        self.assertIn("2s", entry["observed"])
        self.assertIn("1-timeout.html", self.artifacts(job["id"]))
        self.assertIn("1-timeout.png", self.artifacts(job["id"]))

    async def test_partial_submission_and_cancelled_action_evidence(self):
        job = await self.run_recipe([
            {"op": "select", "selector": "#country", "value": "pk"},
            {"op": "check", "selector": "#plan-basic"},
            {"op": "check", "selector": "#news"},
            {"op": "fill", "selector": "#notes", "value": "Test preference"},
            {"op": "click", "selector": "#save"},
        ])
        self.assertEqual(job["status"], "completed")
        proof = job["result"]["actions"][-1]["submission"]
        self.assertFalse(proof["verified"])
        self.assertIn("news", proof["unverified_fields"])
        self.assertIn("notes", proof["verified_fields"])
        self.assertEqual(proof["mismatched_fields"], [])

        body = self.save_documents([{"op": "wait", "value": "5000", "timeout_ms": 8000}])
        key = self.store.enqueue("test", "operator", "fixture", body, time.time())
        async with asyncio.timeout(10):
            while True:
                job = self.store.job("test", key)
                if (job.get("result") or {}).get("actions"):
                    break
                await asyncio.sleep(.05)
        self.store.cancel("test", "operator", key)
        async with asyncio.timeout(10):
            while True:
                job = self.store.job("test", key)
                if job["status"] == "cancelled":
                    break
                await asyncio.sleep(.05)
        self.assertEqual(job["result"]["actions"][0]["state"], "cancelled")
        self.assertIn("1-cancelled.html", self.artifacts(key))
        self.assertIn("1-cancelled.png", self.artifacts(key))

    async def test_new_tab_switch_close_and_blank_tab(self):
        actions = [
            {"op": "new", "value": self.url + "/details.html"},
            {"op": "text", "selector": "body", "value": "Wireless Keyboard"},
            {"op": "tab", "value": "0"},
            {"op": "text", "selector": "h1", "value": "Form Controls Lab"},
            {"op": "tab", "value": "1"},
            {"op": "close"},
            {"op": "text", "selector": "h1", "value": "Form Controls Lab"},
            {"op": "new"},
            {"op": "close"},
        ]
        job = await self.run_recipe(actions)
        self.assertEqual(job["status"], "completed", job["result"])
        result = job["result"]
        self.assertTrue(all(entry["state"] == "passed" for entry in result["actions"]), result["actions"])
        self.assertEqual(result["actions"][0]["new_tab"]["url"], self.url + "/details.html")
        self.assertEqual(result["actions"][2]["active_tab"], 0)
        self.assertEqual(result["actions"][4]["active_tab"], 1)
        self.assertEqual(result["actions"][5]["closed_tab"], 1)
        self.assertEqual(result["actions"][5]["active_tab"], 0)
        self.assertEqual(result["actions"][7]["new_tab"]["url"], "about:blank")

    async def test_upload_and_download_path_restrictions(self):
        for op in ("upload", "download"):
            for path in ("../secret.txt", "/etc/passwd", "a\\b.txt", "a/../../b.txt",
                         "a\x00b.txt", "missing/", ".hidden", "a//b.txt"):
                with self.subTest(op=op, path=path):
                    with self.assertRaises(ValidationError):
                        Recipe.model_validate({"actions": [
                            {"op": op, "selector": "#file" if op == "upload" else "#download", "value": path}]})
        with self.assertRaises(ValidationError):
            Recipe.model_validate({"actions": [{"op": "select", "selector": "#country", "value": " "}]})
        with self.assertRaises(ValidationError):
            Recipe.model_validate({"actions": [{"op": "key", "value": "F13"}]})
        with self.assertRaises(ValidationError):
            Recipe.model_validate({"actions": [{"op": "wait", "selector": "#later", "value": "unknown"}]})
        with self.assertRaises(ValidationError):
            Recipe.model_validate({"actions": [{"op": "new", "value": self.url + "/details.html?query=1"}]})

        self.assertEqual(suggested_download_name("../../outside.txt"), "outside.txt")
        self.assertEqual(suggested_download_name("report (1).txt"), "report__1_.txt")
        self.assertEqual(suggested_download_name("..."), "download")
        with self.assertRaises(QAError):
            suggested_download_name("../..")
        self.assertEqual(suggested_download_name("sample.txt"), "sample.txt")

        with TemporaryDirectory() as temp:
            temp = Path(temp)
            root = temp / "fixtures"
            root.mkdir()
            outside = temp / "outside.txt"
            outside.write_text("outside secret")
            (root / "link.txt").symlink_to(outside)
            with (root / "big.bin").open("wb") as handle:
                handle.truncate(MAX_FIXTURE_BYTES + 1)
            with patch.dict(os.environ, {"STUDIO_QA_FIXTURE_DIR": str(root)}):
                resolved = fixture_root()
                for name, message in (("link.txt", "symbolic links"), ("missing.txt", "unavailable"),
                                      ("big.bin", "size limit")):
                    with self.subTest(name=name):
                        with self.assertRaises(QAError) as caught:
                            resolve_fixture_file(resolved, name)
                        self.assertEqual(caught.exception.category, "fixture_access")
                        self.assertIn(message, str(caught.exception))

        with TemporaryDirectory() as temp:
            seed = Path(temp) / "downloads"
            seed.mkdir()
            outside = Path(temp) / "outside"
            outside.mkdir()
            (seed / "escape").symlink_to(outside)
            root = seed.resolve()
            with self.assertRaises(QAError) as caught:
                download_destination(root, "escape/file.txt")
            self.assertEqual(caught.exception.category, "fixture_access")
            self.assertIn("symbolic links", str(caught.exception))
            nested = download_destination(root, "safe/nested/file.txt")
            self.assertEqual(nested, root / "safe" / "nested" / "file.txt")
            self.assertTrue(nested.parent.is_dir())
            self.assertEqual(list(outside.iterdir()), [])

        with TemporaryDirectory() as temp:
            root = Path(temp) / "fixtures"
            root.mkdir()
            outside = Path(temp) / "outside.txt"
            outside.write_text("outside secret")
            (root / "link.txt").symlink_to(outside)
            with patch.dict(os.environ, {"STUDIO_QA_FIXTURE_DIR": str(root)}):
                job = await self.run_recipe([
                    {"op": "upload", "selector": "#file", "value": "link.txt"}])
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["result"]["failure_category"], "fixture_access")
            self.assertEqual(job["result"]["actions"][0]["failure_category"], "fixture_access")
            self.assertNotIn("outside secret", json.dumps(job))
