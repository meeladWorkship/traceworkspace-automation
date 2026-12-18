"""Interactive dashboard coverage with a real browser and a loopback fixture."""
import asyncio
import json
import os
import socket
import threading
import unittest
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, patch

import uvicorn
from playwright.async_api import async_playwright, expect

from . import test_studio
from . import server


class InteractiveConditions(unittest.IsolatedAsyncioTestCase):
    async def test_condition_present_absent_and_removed_during_approval(self):
        remove_gate = threading.Event()
        removal_seen = threading.Event()
        clicks = []

        class Fixture(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                content_type = "text/plain"
                if self.path == "/gate":
                    body = b"remove" if remove_gate.is_set() else b"keep"
                elif self.path == "/removed":
                    removal_seen.set()
                    body = b""
                elif self.path.startswith("/clicked/"):
                    clicks.append(self.path.rsplit("/", 1)[-1])
                    body = b""
                elif self.path in ("/present", "/absent", "/changing"):
                    name = self.path[1:]
                    gate = '<button type="button" id="gate">Gate</button>' if name != "absent" else ""
                    remove = """
                        const timer = setInterval(async () => {
                            if (await (await fetch('/gate')).text() === 'remove') {
                                clearInterval(timer);
                                document.querySelector('#gate')?.remove();
                                await fetch('/removed');
                            }
                        }, 50);
                    """ if name == "changing" else ""
                    content_type = "text/html"
                    body = f"""<!doctype html><title>Condition QA fixture</title>
                        <main>{gate}<button type="button" id="continue">Continue</button>
                        <p id="result">Ready</p></main>
                        <script>
                        document.querySelector('#continue').addEventListener('click', () => {{
                            document.querySelector('#result').textContent = 'Clicked';
                            fetch('/clicked/{name}');
                        }});
                        {remove}
                        </script>""".encode()
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

        fixture = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        thread = threading.Thread(target=fixture.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(fixture.server_close)
        self.addCleanup(fixture.shutdown)

        chat = AsyncMock(side_effect=AssertionError("These deterministic runs require no model calls"))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            dashboard = f"http://127.0.0.1:{port}"
            app = uvicorn.Server(uvicorn.Config(server.app, lifespan="off", log_level="error"))
            app.capture_signals = nullcontext
            with patch.dict(os.environ, {"STUDIO_PORT": str(port), "DISPLAY": "", "WAYLAND_DISPLAY": ""}), \
                    patch.object(server, "slot", asyncio.Semaphore(1)), \
                    patch.object(server, "request", return_value={"models": [{"name": "qwen3.5:9b"}]}), \
                    patch("studio.core.chat", chat):
                service = asyncio.create_task(app.serve(sockets=[listener]))
                try:
                    async with asyncio.timeout(55), async_playwright() as playwright:
                        while not app.started:
                            await asyncio.sleep(0.02)
                        browser = await playwright.chromium.launch()
                        try:
                            for mode, expected in (("present", "click"), ("absent", "screenshot"),
                                                   ("changing", "screenshot")):
                                with self.subTest(mode=mode):
                                    page = await browser.new_page()
                                    try:
                                        await page.goto(dashboard)
                                        await page.locator("#json").fill(json.dumps({
                                            "url": f"http://127.0.0.1:{fixture.server_port}/{mode}",
                                            "instructions": "If the Gate button is visible, click Continue. "
                                                            "Otherwise take a screenshot.",
                                            "timeout": 25,
                                        }))
                                        await page.locator("#auth").check()
                                        async with page.expect_response(
                                            lambda response: "/api/runs?" in response.url
                                            and response.request.method == "POST"
                                        ) as submitted:
                                            await page.locator("#run").click()
                                        run_id = (await (await submitted.value).json())["id"]
                                        if mode != "absent":
                                            await expect(page.locator("#status")).to_have_attribute("data-state", "paused", timeout=10000)
                                            await expect(page.locator("#prompt")).to_contain_text("Approve click on Continue")
                                            if mode == "changing":
                                                remove_gate.set()
                                                self.assertTrue(await asyncio.to_thread(removal_seen.wait, 5))
                                            await page.locator("#resume").click()
                                        await expect(page.locator("#status")).to_have_attribute("data-state", "completed", timeout=15000)
                                        report = await (await page.request.get(f"{dashboard}/api/runs/{run_id}")).json()
                                        self.assertEqual([item["action"] for item in report["evidence"]], [expected])
                                        self.assertEqual(report["model_call_count"], 0)
                                        self.assertEqual([step["status"] for step in report["objectives"]],
                                                         ["completed", "skipped"] if mode == "present"
                                                         else ["skipped", "completed"])
                                        approval_count = sum(message.startswith("Approve click") for _, message in report["logs"])
                                        self.assertEqual(approval_count, 0 if mode == "absent" else 1)
                                        if mode == "changing":
                                            self.assertIn("Condition changed before the click", str(report["actions"]))
                                    finally:
                                        await page.close()
                        finally:
                            await browser.close()
                finally:
                    app.should_exit = True
                    await service
        chat.assert_not_awaited()
        self.assertEqual(clicks, ["present"])
