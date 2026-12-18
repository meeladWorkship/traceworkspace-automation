"""Real interactive dashboard acceptance for compound tasks and pixel evidence."""
import asyncio
import functools
import json
import os
import socket
import threading
import unittest
from contextlib import nullcontext
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, patch

import uvicorn
from playwright.async_api import async_playwright, expect

from .test_studio import server


# Saved user instruction from run 081a2929786e499bbb4517838e0be196.
SAVED_INSTRUCTION = (
    "Inspect the page. If an Export Report button exists, click it; otherwise skip it. "
    "Search for Wireless Keyboard and verify the displayed result. "
    "If Canada is available in the country dropdown, select Canada; otherwise select Pakistan. "
    "Load dynamic content and verify that it appears. Scroll to the bottom and then return to the top. "
    "Capture a screenshot and report all completed and skipped actions."
)


SAVED_VISUAL_INSTRUCTIONS = (
    ("64441121399240eaa0c3a30f5b9702b5",
     "Capture a screenshot of the page. Capture another screenshot without changing the page. "
     "Compare both screenshots and verify that they match. Report the visual difference."),
    ("c12be72e1a454949be08f8ce25d75701",
     "Take a screenshot. Take a screenshot. Compare the two screenshots and verify that they match."),
)


class Fixture(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path != "/visual":
            return super().do_GET()
        body = b"""<!doctype html><title>Pixel fixture</title>
        <main><button type="button" onclick="document.body.style.background='#149ac7'">Change color</button></main>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class LiveWorkflows(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        handler = functools.partial(Fixture, directory=Path(__file__).resolve().parent.parent / "fixtures")
        fixture = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=fixture.serve_forever, daemon=True).start()
        self.addCleanup(fixture.server_close)
        self.addCleanup(fixture.shutdown)
        self.fixture = f"http://127.0.0.1:{fixture.server_port}"
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        self.dashboard = f"http://127.0.0.1:{port}"
        self.chat = AsyncMock(side_effect=AssertionError("Bound workflows must not call Ollama"))
        self.enterContext(patch("studio.core.chat", self.chat))
        self.enterContext(patch.object(server, "request", return_value={"models": [{"name": "qwen3.5:9b"}]}))
        self.enterContext(patch.object(server, "slot", asyncio.Semaphore(1)))
        self.enterContext(patch.dict(os.environ, {"STUDIO_PORT": str(port), "DISPLAY": "", "WAYLAND_DISPLAY": ""}))
        app = uvicorn.Server(uvicorn.Config(server.app, lifespan="off", log_level="error"))
        app.capture_signals = nullcontext
        service = asyncio.create_task(app.serve(sockets=[listener]))

        async def stop():
            app.should_exit = True
            await service

        self.addAsyncCleanup(stop)
        async with asyncio.timeout(8):
            while not app.started:
                await asyncio.sleep(0.02)
        pw = await self.enterAsyncContext(async_playwright())
        self.browser = await pw.chromium.launch()
        self.addAsyncCleanup(self.browser.close)

    async def submit(self, path, instructions, approvals=(), status="completed", **settings):
        page = await self.browser.new_page()
        try:
            await page.goto(self.dashboard)
            await page.locator("#json").fill(json.dumps({
                "url": self.fixture + path, "instructions": instructions,
                "max_steps": 30, "timeout": 35, "headless": False, **settings,
            }))
            await page.locator("#auth").check()
            async with page.expect_response(lambda response: "/api/runs?" in response.url
                                            and response.request.method == "POST") as submitted:
                await page.locator("#run").click()
            run_id = (await (await submitted.value).json())["id"]
            previous = ""
            seen = []
            while True:
                state = await page.wait_for_function("""previous => {
                    const status = document.querySelector('#status').dataset.state;
                    const prompt = document.querySelector('#prompt').textContent;
                    if (status === 'paused' && prompt && prompt !== previous) return {status,prompt};
                    if (['completed','failed','partial','timed out','cancelled'].includes(status)) return {status};
                }""", arg=previous, timeout=15000)
                result = await state.json_value()
                if result["status"] != "paused":
                    break
                previous = result["prompt"]
                if len(seen) >= len(approvals):
                    self.fail(f"Unexpected approval: {previous}")
                self.assertTrue(previous.startswith(approvals[len(seen)]), previous)
                seen.append(previous)
                await page.locator("#resume").click()
            report = await (await page.request.get(f"{self.dashboard}/api/runs/{run_id}")).json()
            self.assertEqual(report["status"], status, report["logs"][-10:])
            self.assertEqual(len(seen), len(approvals))
            self.assertEqual(report["model_call_count"], 0)
            await expect(page.get_by_role("heading", name="Result Overview")).to_be_visible()
            await expect(page.locator("#report")).to_be_hidden()
            await page.get_by_text("Advanced Technical Details", exact=True).click()
            await expect(page.locator("#report")).to_be_visible()
            for name, label in report["images"]:
                if label.endswith(" · screenshot") and path == "/visual":
                    response = await page.request.get(f"{self.dashboard}/api/images/{name}")
                    self.assertEqual(response.headers["content-type"], "image/png")
            return report
        finally:
            await page.close()

    async def test_saved_instruction(self):
        report = await self.submit("/advanced.html", SAVED_INSTRUCTION, (
            "Approve key on Search products", "Approve select on Country", "Approve click on Load Content",
        ))
        evidence = report["evidence"]
        self.assertEqual([e["action"] for e in evidence],
                         ["fill","key","verify","select","click","wait","scroll","scroll","screenshot"])
        self.assertIn("Wireless Keyboard", evidence[2]["result"])
        self.assertEqual(evidence[3]["parameters"]["value"], "Pakistan")
        self.assertIn("Dynamic content loaded successfully", evidence[5]["result"])
        self.assertEqual([e["result"]["boundary"] for e in evidence[6:8]], ["bottom","top"])
        self.assertEqual([step["target"] for step in report["objectives"] if step["status"]=="skipped"],
                         ["export report","country"])
        self.assertIn("Select Canada", report["review"]["summary"])
        self.chat.assert_not_awaited()
        print("Saved instruction:", report["id"], "completed")

    async def test_saved_visual_instructions(self):
        for original, instructions in SAVED_VISUAL_INSTRUCTIONS:
            with self.subTest(original=original):
                report = await self.submit("/advanced.html", instructions, max_steps=15, timeout=300)
                self.assertEqual(report["pending"], [])
                self.assertEqual([step["status"] for step in report["objectives"]],
                                 ["completed"] * 3)
                self.assertEqual([entry["action"] for entry in report["actions"]],
                                 ["screenshot", "screenshot", "compare"])
                first, second, comparison = report["evidence"]
                result = comparison["result"]
                self.assertEqual(result["expected"], "match")
                self.assertEqual(result["changed_pixel_ratio"], 0)
                self.assertTrue(result["matches_expectation"])
                self.assertEqual(result["images"], [first["result"]["image"], second["result"]["image"]])
                self.assertEqual(len(set(result["images"])), 2)
                self.assertIn("0.00% changed pixels", report["review"]["summary"])
                self.assertFalse(report.get("rejections"))
                print("Replayed", original, "as", report["id"], "with", result["changed_pixel_ratio"], "changed")
        self.chat.assert_not_awaited()

    async def test_visual_comparisons(self):
        for middle, assertion, status in (
            ("", "match", "completed"),
            ("Click Change color. ", "differ", "completed"),
            ("Click Change color. ", "match", "partial"),
        ):
            with self.subTest(assertion=assertion, status=status):
                report = await self.submit("/visual", "Take a screenshot. " + middle +
                                           f"Take a screenshot. Compare both screenshots and verify that they {assertion}.",
                                           ("Approve click on Change color",) if middle else (), status)
                measurement = next(row["result"] for row in report["actions"] if row["action"]=="compare")
                self.assertEqual(measurement["outcome"], "changed" if middle else "match")
                self.assertEqual(measurement["changed_pixel_ratio"] > 0, bool(middle))
                self.assertEqual(measurement["matches_expectation"], status=="completed")
                self.assertEqual([row["action"] for row in report["actions"]],
                                 ["screenshot", *(["click"] if middle else []), "screenshot", "compare"])
                self.assertEqual(len(set(measurement["images"])), 2)
                self.assertEqual(measurement["images"],
                                 [row["result"]["image"] for row in report["evidence"] if row["action"]=="screenshot"])
                print("Visual comparison:", report["id"], measurement["changed_pixel_ratio"], status)
        self.chat.assert_not_awaited()
