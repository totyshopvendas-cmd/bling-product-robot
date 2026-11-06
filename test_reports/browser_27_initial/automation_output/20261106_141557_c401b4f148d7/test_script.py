async def run_test(page, output_dir, page_url):
    try:
        await page.set_viewport_size({'width': 1920, 'height': 1080})
        await page.get_by_test_id('variation-analyzer-page').wait_for(timeout=20000)
        await page.screenshot(path='/app/test_reports/browser_27_initial/automation_output/20261106_141557_c401b4f148d7/initial.jpeg', type="jpeg", quality=40, full_page=False)
        print('PASS: public variation analyzer loads')
    except Exception as e:
        print(f'FAIL: initial load: {e}')
