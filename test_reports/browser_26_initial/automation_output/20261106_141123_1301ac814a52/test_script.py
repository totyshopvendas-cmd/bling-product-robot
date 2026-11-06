async def run_test(page, output_dir, page_url):
    try:
        await page.set_viewport_size({"width":1920,"height":800})
        await page.get_by_test_id('variation-analyzer-page').wait_for(state='visible',timeout=20000)
        print('PASS: detector page loads')
        await page.screenshot(path='/app/test_reports/browser_26_initial/automation_output/20261106_141123_1301ac814a52/variation_26_initial.jpeg', type="jpeg", quality=40, full_page=False)
    except Exception as e:
        print(f'FAIL: initial load {e}')
