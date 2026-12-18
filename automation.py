from playwright.sync_api import sync_playwright
import time

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    page = browser.new_page()

    start = time.perf_counter()

    page.set_content("""
        <h1>Browser Automation</h1>
        <input id="name" placeholder="Enter name">
        <button onclick="document.querySelector('#result').innerText='Success'">
            Submit
        </button>
        <p id="result"></p>
        <div style="height:1500px"></div>
        <h2>End of page</h2>
    """)

    page.fill("#name", "Daniyal")
    page.get_by_role("button", name="Submit").click()

    assert page.locator("#result").inner_text() == "Success"
    print("Typing and clicking: PASSED")

    page.get_by_text("End of page").scroll_into_view_if_needed()
    print("Scrolling: PASSED")

    page.screenshot(path="screenshot.png")
    print("Screenshot: PASSED")

    print(f"Execution time: {time.perf_counter()-start:.2f}s")

    input("Press Enter to close browser...")
    browser.close()
