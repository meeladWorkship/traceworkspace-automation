from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    page = browser.new_page()

    page.goto("https://example.com")
    print("Website:", page.title())
    print("URL:", page.url)
    print("Content:", page.locator("body").inner_text())

    page.screenshot(path="website.png")

    input("Press Enter to close browser...")
    browser.close()
