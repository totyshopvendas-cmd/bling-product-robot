async def run_test(page, output_dir, page_url):
    try:
        await page.set_viewport_size({'width':1920,'height':800})
        await page.get_by_test_id('manual-sku').wait_for(timeout=20000)
        print('PASS frontend Bling loads without enrichment submission')
    except Exception as e:
        print('FAIL frontend load',repr(e))
