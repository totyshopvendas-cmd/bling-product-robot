async def run_test(page, output_dir, page_url):
    try:
        await page.set_viewport_size({"width":1920,"height":1080})
        await page.get_by_test_id('dropper-page').wait_for(timeout=20000)
        print('PASS: Dropper page loads')
        print('State:', await page.get_by_test_id('dropper-state-status').inner_text())
        print('Current:', await page.get_by_test_id('dropper-current-action').inner_text())
        print('Captured PRODDP2404:', await page.get_by_test_id('dropper-product-PRODDP2404').count())
        print('Product images rendered:', await page.locator('[data-testid="dropper-products-card"] img').count())
        print('Preview images rendered:', await page.locator('[data-testid="dropper-preview-card"] img').count())
        print('Preview:', await page.get_by_test_id('dropper-preview-card').inner_text() if await page.get_by_test_id('dropper-preview-card').count() else 'none')
        error_text = await page.evaluate("""() => { const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]')); return errorElements.map(el => el.textContent).join(", "); }""")
        print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')
    except Exception as e:
        print('FAIL:', str(e))
