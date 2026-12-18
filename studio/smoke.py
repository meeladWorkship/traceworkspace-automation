"""Opt-in live integration check against the local fixture and running studio."""
import json
import secrets
from playwright.sync_api import sync_playwright

def main():
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        try:
            page=browser.new_page()
            page.goto("http://127.0.0.1:8000/")
            page.locator("#json").fill("{")
            assert page.locator("#run").is_disabled()
            query=secrets.token_hex(4)
            expected="Search results for: "+query
            task=dict(url="http://127.0.0.1:8765/",query=query,
                      instructions="Enter the query in the search field, submit the search, verify the displayed results, scroll to the bottom, extract the page text and take a screenshot.",
                      expected=[expected],max_steps=12,timeout=240)
            page.locator("#json").fill(json.dumps(task))
            page.locator("#format").click()
            page.locator("#auth").check()
            page.locator("#run").click()
            for _ in range(5):
                page.wait_for_function("""()=>!['Idle','queued','running'].includes(document.querySelector('#status').innerText)""",timeout=260000)
                if page.locator("#status").inner_text()!="paused":
                    break
                prompt=page.locator("#prompt").inner_text()
                if not prompt.startswith("Approve click on Search at "+task["url"]+"?"):
                    page.locator("#stop").click()
                    raise RuntimeError("Unexpected approval: "+prompt)
                page.locator("#resume").click()
                page.locator("#resume").wait_for(state="hidden")
            report=page.request.get("http://127.0.0.1:8000"+page.locator("#report").get_attribute("href")).json()
            assert report["status"]=="completed",report["logs"][-5:]
            assert any(expected in str(e["result"]) for e in report["evidence"])
            assert report["images"] and report["review"]["citations"]
            evidence=report["evidence"]
            assert any(e["action"]=="scroll" and e["result"]["boundary"]=="bottom" for e in evidence)
            assert any(e["action"]=="extract" and expected in e["result"] for e in evidence)
            assert any(e["action"]=="screenshot" and e["result"]["image"] in
                       {i[0] for i in report["images"]} for e in evidence)
            assert any(e["action"]=="verify" and expected in str(e["result"]) for e in evidence)
            print("Live QA verified",report["id"])
        finally:
            browser.close()

if __name__=="__main__":
    main()
