"""Pixel comparison for lossless browser captures."""
import base64


def supports_expectation(result, expected):
    ratio=result.get("changed_pixel_ratio")
    images=result.get("images",[])
    if type(ratio) not in (int,float) or not 0<=ratio<=1 or len(images)!=2 or images[0]==images[1]:
        return False
    return expected in ("any","changed" if ratio else "match")


async def compare_pngs(context, baseline, actual):
    """Compare decoded pixels in a clean page, away from the site's scripts."""
    page = await context.new_page()
    try:
        images = ["data:image/png;base64," + base64.b64encode(data).decode() for data in (baseline, actual)]
        return await page.evaluate("""async sources => {
            const images = await Promise.all(sources.map(async source => {
                const image = new Image();
                image.src = source;
                await image.decode();
                return image;
            }));
            const [first, second] = images;
            if (first.width !== second.width || first.height !== second.height) return 1;
            const canvas = document.createElement('canvas');
            canvas.width = first.width;
            canvas.height = first.height;
            const context = canvas.getContext('2d', {willReadFrequently: true});
            const pixels = images.map(image => {
                context.clearRect(0, 0, canvas.width, canvas.height);
                context.drawImage(image, 0, 0);
                return context.getImageData(0, 0, canvas.width, canvas.height).data;
            });
            let changed = 0;
            for (let i = 0; i < pixels[0].length; i += 4) {
                if (pixels[0][i] !== pixels[1][i] || pixels[0][i + 1] !== pixels[1][i + 1]
                    || pixels[0][i + 2] !== pixels[1][i + 2] || pixels[0][i + 3] !== pixels[1][i + 3]) changed++;
            }
            return changed / (canvas.width * canvas.height);
        }""", images)
    finally:
        await page.close()




# The capture stylesheet also covers text controls added or filled while a capture is in progress.
# Keeping the fill transparent preserves the control border, background, and public placeholder.
TEXT_CONTROL = ",".join([
    "textarea", "input:not([type])",
    *(f"input[type={kind} i]" for kind in ("text", "email", "password", "search", "tel", "url", "number")),
])
PUBLIC_PICKER = 'input[readonly]:is([role=combobox], [aria-haspopup=listbox]):not([type=password i])'
PRIVATE_TEXT_STYLE = f"""
    :is({TEXT_CONTROL}):not(:placeholder-shown):not({PUBLIC_PICKER}) {{
        -webkit-text-fill-color: transparent !important;
        text-shadow: none !important;
    }}
    :is(input[type=file i], [contenteditable]:not([contenteditable=false])),
    [contenteditable]:not([contenteditable=false]) * {{
        -webkit-text-fill-color: transparent !important;
        text-shadow: none !important;
    }}
    input[type=file i]::file-selector-button,
    [contenteditable][data-placeholder]:empty::before {{
        -webkit-text-fill-color: currentColor !important;
    }}
    :is([data-private], [data-sensitive]),
    :is([data-private], [data-sensitive]) *,
    [contenteditable]:not([contenteditable=false]) :is(img, video, canvas, svg, iframe),
    select:is([autocomplete~="current-password" i], [autocomplete~="new-password" i], [autocomplete~="one-time-code" i]),
    :is(input, select):is([autocomplete~="cc-number" i], [autocomplete~="cc-csc" i], [autocomplete~="bday" i]):not(:placeholder-shown) {{
        visibility: hidden !important;
    }}
"""


async def private_screenshot(page, **options):
    """Redact sensitive content during capture while leaving public control states visible."""
    return await page.screenshot(**options, style=PRIVATE_TEXT_STYLE)
