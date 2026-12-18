import json
from playwright.sync_api import sync_playwright

def execute(page, action):
    name = action["action"]

    if name == "inspect":
        return page.locator("body").inner_text()

    if name == "type":
        field = page.get_by_placeholder(action["target"])
        field.fill(action["text"])
        assert field.input_value() == action["text"]
        return "Typing verified"

    if name == "click":
        page.get_by_role(
            "button", name=action["target"], exact=True
        ).click()
        return "Click executed"

    if name == "scroll":
        page.mouse.wheel(0, action["pixels"])
        return "Scroll executed"

    if name == "verify":
        page.get_by_text(
            action["text"], exact=True
        ).wait_for(state="visible", timeout=5000)
        return "Expected content verified"

    if name == "screenshot":
        page.screenshot(path="qa-result.png")
        return "Screenshot saved"

    raise ValueError("Unsupported action: " + name)

actions = [
    {"action": "inspect"},
    {"action": "type",
     "target": "Search products",
     "text": "Laptop"},
    {"action": "click", "target": "Search"},
    {"action": "verify",
     "text": "Search results for: Laptop"},
    {"action": "scroll", "pixels": 1000},
    {"action": "screenshot"}
]

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    page = browser.new_page()
    page.goto("http://127.0.0.1:8765/")

    results = []

    for index, action in enumerate(actions, 1):
        try:
            result = execute(page, action)
            print(f"[{index}] {action['action']}: {result}")
            results.append({
                "action": action["action"],
                "status": "passed",
                "result": result
            })
        except Exception as e:
            print(f"FAILED: {e}")
            results.append({
                "action": action["action"],
                "status": "failed",
                "error": str(e)
            })
            break

    with open("qa-report.json", "w") as f:
        json.dump(results, f, indent=2)

    input("Press Enter to close browser...")
    browser.close()
