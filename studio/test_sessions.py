import asyncio
import os
import socket
from contextlib import nullcontext
from unittest.mock import patch

import uvicorn
from playwright.async_api import async_playwright, expect
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from .qa_api import SESSION_TTL, events, fingerprint
from .qa_store import Store
from .test_studio import http, server


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_lifecycle_and_authentication_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"sessions.db"
            store = Store(path)
            server.app.state.qa_store = store
            tokens = {"first/operator":"a"*40,"second/viewer":"b"*40}
            server.app.state.qa_tokens = tokens
            base = "/api/qa/session"
            try:
                self.assertEqual((await http(base+"/login","POST",bearer="invalid"))[0],401)
                code, _, headers = await http(base+"/login","POST",bearer=tokens["first/operator"],
                                               include_headers=True,scheme="https")
                self.assertEqual(code,200)
                cookie = headers[b"set-cookie"]
                for flag in (b"HttpOnly",b"Secure",b"SameSite=strict",b"Path=/api/qa",b"Max-Age=604800"):
                    self.assertIn(flag,cookie)
                credentials = [(b"cookie",cookie.split(b";",1)[0])]
                secret = credentials[0][1].split(b"=",1)[1].decode()
                row = tuple(store.db.execute("SELECT * FROM qa_sessions").fetchone())
                self.assertEqual(row[0],fingerprint(secret))
                self.assertNotIn(secret,row)
                self.assertNotIn(tokens["first/operator"],row)
                self.assertAlmostEqual(row[3]-time.time(),SESSION_TTL,delta=2)
                store.db.close()
                store = Store(path)
                server.app.state.qa_store = store
                results = await asyncio.gather(*(http(base,extra_headers=credentials) for _ in range(3)))
                self.assertTrue(all(status==200 and body["workspace"]=="first" and body["actor"]=="operator"
                                    for status,body in results))
                self.assertEqual((await http(base,bearer=tokens["second/viewer"]))[1]["workspace"],"second")
                self.assertEqual((await http(base+"/logout","POST",extra_headers=credentials,token=False))[0],403)
                self.assertEqual((await http(base+"/logout","POST",extra_headers=[
                    *credentials,(b"origin",b"https://elsewhere.invalid")]))[0],403)
                self.assertEqual((await http(base+"/logout","POST",extra_headers=credentials))[0],200)
                self.assertEqual((await http(base,extra_headers=credentials))[0],401)
                for value in ("malformed","x"*43):
                    self.assertEqual((await http(base,extra_headers=[(b"cookie",f"trace_qa_session={value}".encode())]))[0],401)
                for invalidation in ("expiry","rotation","revocation"):
                    _,_,headers=await http(base+"/login","POST",bearer=tokens["first/operator"],include_headers=True)
                    credentials=[(b"cookie",headers[b"set-cookie"].split(b";",1)[0])]
                    if invalidation=="expiry":
                        store.db.execute("UPDATE qa_sessions SET expires=0")
                    elif invalidation=="rotation":
                        tokens["first/operator"]="c"*40
                    else:
                        tokens.pop("first/operator")
                    self.assertEqual((await http(base,extra_headers=credentials))[0],401)
            finally:
                store.db.close()

    async def test_event_stream_closes_after_logout(self):
        with tempfile.TemporaryDirectory() as directory:
            store=Store(Path(directory)/"sessions.db")
            try:
                server.app.state.qa_store=store
                token="d"*40
                server.app.state.qa_tokens={"fixture/operator":token}
                _, _, headers=await http("/api/qa/session/login","POST",bearer=token,include_headers=True)
                credentials=[(b"cookie",headers[b"set-cookie"].split(b";",1)[0])]
                secret=credentials[0][1].split(b"=",1)[1].decode()
                key=store.enqueue("fixture","operator","test",{},time.time())
                async def connected():
                    return False
                request=SimpleNamespace(app=server.app, headers={}, cookies={"trace_qa_session":secret},
                                        is_disconnected=connected)
                response=await events(key,request,(store,"fixture","operator"))
                self.assertIn(key,await anext(response.body_iterator))
                await http("/api/qa/session/logout","POST",extra_headers=credentials)
                with self.assertRaises(StopAsyncIteration):
                    await anext(response.body_iterator)
            finally:
                store.db.close()


    async def test_dashboard_session_survives_browser_restart(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket() as listener:
            listener.bind(("127.0.0.1",0))
            port=listener.getsockname()[1]
            store=Store(Path(directory)/"sessions.db")
            server.app.state.qa_store=store
            token="p"*40
            server.app.state.qa_tokens={"fixture/operator":token}
            app=uvicorn.Server(uvicorn.Config(server.app,lifespan="off",log_level="error"))
            app.capture_signals=nullcontext
            url=f"http://127.0.0.1:{port}"
            with patch.dict(os.environ,{"STUDIO_PORT":str(port)}), patch.object(server,"request",return_value={"models":[]}):
                service=asyncio.create_task(app.serve(sockets=[listener]))
                try:
                    async with asyncio.timeout(25), async_playwright() as pw:
                        while not app.started:
                            await asyncio.sleep(.02)
                        profile=str(Path(directory)/"profile")
                        context=await pw.chromium.launch_persistent_context(profile)
                        try:
                            page=context.pages[0]
                            await page.goto(url+"/campaigns.html")
                            await page.locator("#qa-token").fill(token)
                            await page.get_by_role("button",name="Connect").click()
                            await expect(page.get_by_role("button",name="Logout")).to_be_visible()
                            await page.reload()
                            await expect(page.get_by_role("button",name="Logout")).to_be_visible()
                            await page.goto(url+"/")
                            await page.get_by_role("link",name="Campaigns").click()
                            await expect(page.get_by_role("button",name="Logout")).to_be_visible()
                            self.assertFalse(await page.evaluate(
                                "(token) => [localStorage, sessionStorage].some(storage => JSON.stringify(storage).includes(token))",token))
                        finally:
                            await context.close()
                        replacement=listener.dup()
                        self.addCleanup(replacement.close)
                        app.should_exit=True
                        await service
                        store.db.close()
                        store=Store(Path(directory)/"sessions.db")
                        server.app.state.qa_store=store
                        app=uvicorn.Server(uvicorn.Config(server.app,lifespan="off",log_level="error"))
                        app.capture_signals=nullcontext
                        service=asyncio.create_task(app.serve(sockets=[replacement]))
                        while not app.started:
                            await asyncio.sleep(.02)
                        context=await pw.chromium.launch_persistent_context(profile)
                        try:
                            page=context.pages[0]
                            await page.goto(url+"/campaigns.html")
                            await expect(page.get_by_role("button",name="Logout")).to_be_visible()
                            await page.get_by_role("button",name="Logout").click()
                            await expect(page.get_by_role("button",name="Connect")).to_be_visible()
                        finally:
                            await context.close()
                finally:
                    app.should_exit=True
                    await service
                    store.db.close()
