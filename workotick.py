from playwright.sync_api import sync_playwright
from datetime import datetime
import time
import hashlib

def log(message):
    print(f"[{datetime.now():%H:%M:%S}] {message}", flush=True)

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    page = browser.new_page()

    page.on("console", lambda msg: log(f"Console: {msg.text}") if msg.type == "error" else None)
    page.on("pageerror", lambda error: log(f"Page error: {error}"))
    page.on("requestfailed", lambda req: log(f"Request failed: {req.url}"))
    page.on("response", lambda res: log(f"HTTP error: {res.status} {res.url}") if res.status >= 400 else None)

    start = time.perf_counter()

    log("Opening Workotick")
    response = page.goto(
        "https://workotick.com/",
        wait_until="domcontentloaded"
    )

    log(f"HTTP status: {response.status}")
    log(f"Title: {page.title()}")

    learning = page.get_by_role("link", name="Learning", exact=False)

    if learning.count() > 0:
        learning.first.click()
        page.wait_for_load_state("domcontentloaded")
        log(f"Learning page opened: {page.url}")
    else:
        log("Learning link not found")

    content = page.locator("body").inner_text()
    print("\n--- PAGE CONTENT ---\n")
    print(content)

    with open("workotick-content.txt", "w") as f:
        f.write(content)

    page.screenshot(path="workotick.png", full_page=True)

    log(f"Execution time: {time.perf_counter()-start:.2f}s")

    previous = hashlib.sha256(content.encode()).hexdigest()

    log("Live monitoring started. Ctrl+C to stop.")

    try:
        while not page.is_closed():
            page.wait_for_timeout(5000)

            current = page.locator("body").inner_text()
            fingerprint = hashlib.sha256(current.encode()).hexdigest()

            if fingerprint != previous:
                log("Page content changed")
                previous = fingerprint

                with open("workotick-content.txt", "w") as f:
                    f.write(current)

                page.screenshot(path="workotick.png", full_page=True)
            else:
                log(f"Page stable | {page.url}")

    except KeyboardInterrupt:
        log("Monitoring stopped")
    finally:
        browser.close()
