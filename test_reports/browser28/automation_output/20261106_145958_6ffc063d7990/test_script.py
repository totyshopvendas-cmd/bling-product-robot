async def run_test(page, output_dir, page_url):
    try:
     await page.set_viewport_size({"width":1920,"height":1080})
     await page.get_by_test_id('product-exports-page').wait_for(timeout=20000)
     await page.get_by_test_id('export-destination-shopee').wait_for(timeout=30000)
     print('PASS export page loaded; stores', await page.locator('[data-testid^="export-destination-store-"]').count())
     await page.screenshot(path='/app/test_reports/browser28/automation_output/20261106_145958_6ffc063d7990/export28_desktop.jpeg', type="jpeg", quality=40, full_page=False)
    except Exception as e:
     print('FAIL initial load',str(e))
