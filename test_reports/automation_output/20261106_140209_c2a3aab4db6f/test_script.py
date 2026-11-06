async def run_test(page, output_dir, page_url):
    try:
        await page.set_viewport_size({"width":1920,"height":800})
        await page.get_by_test_id('variation-analyzer-page').wait_for()
        print('PASS: analyzer loads')
        await page.screenshot(path='/app/test_reports/automation_output/20261106_140209_c2a3aab4db6f/variation_initial.jpeg', type="jpeg", quality=40, full_page=False)
    except Exception as e:
        print(f'FAIL: {e}')
