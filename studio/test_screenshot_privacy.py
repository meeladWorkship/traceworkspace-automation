import unittest

from playwright.async_api import async_playwright

from .visual import compare_pngs, private_screenshot


class ScreenshotPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_controls_match_reference_and_sensitive_values_are_hidden(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await (await browser.new_context()).new_page()
                for width in (1000, 390):
                    await page.set_viewport_size({"width": width, "height": 560})
                    await page.set_content("""
                        <style>
                        main {background:#d5eaff; padding:1em} input:not([type=radio]) {display:block}
                        fieldset {position:relative; margin:1em 0} .custom {border:1px solid; padding:4px}
                        </style>
                        <main><h1>Public content</h1>
                        <fieldset><legend>Team size</legend>
                          <label><input type=radio name=size checked>Small</label>
                          <label><input type=radio name=size>Large</label>
                        </fieldset>
                        <label>Role <select><option value="">Choose a role</option><option value=member selected>Member</option></select></label>
                        <div class=custom role=combobox aria-expanded=false>Public option</div>
                        <input readonly role=combobox value="Another public option">
                        <label>Contact <input placeholder="Public placeholder"></label>
                        <label>Password <input type=password></label>
                        <div contenteditable></div><span id=private></span><footer>Public footer</footer></main>
                    """)
                    options = {"animations": "disabled", "caret": "hide", "scale": "css"}
                    public_reference = await page.screenshot(**options)
                    self.assertEqual(await compare_pngs(page.context, public_reference,
                                                       await private_screenshot(page, **options)), 0)

                    await page.get_by_label("Contact").fill("private@example.invalid")
                    await page.get_by_label("Password").fill("private password")
                    await page.locator("[contenteditable]").fill("private message")
                    await page.locator("#private").evaluate("""el => {
                        el.setAttribute('data-private', '');
                        el.innerText = 'Private account ID';
                    }""")
                    raw = await page.screenshot(**options)
                    expected = await page.screenshot(**options, style="""
                        input:not([type=radio], [readonly]), [contenteditable] {-webkit-text-fill-color:transparent}
                        #private {visibility:hidden}
                    """)
                    redacted = await private_screenshot(page, **options)
                    self.assertEqual(await compare_pngs(page.context, expected, redacted), 0)
                    self.assertGreater(await compare_pngs(page.context, raw, redacted), 0)
                    self.assertEqual(await page.get_by_label("Contact").input_value(), "private@example.invalid")
            finally:
                await browser.close()
