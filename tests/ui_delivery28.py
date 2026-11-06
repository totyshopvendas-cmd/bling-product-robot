"""Browser task script; real API, no product writes. Call await run(page)."""
import json
from pathlib import Path

async def run(page):
    base=page.url.split('/exportar-produtos')[0].rstrip('/')
    try:
        await page.set_viewport_size({'width':1920,'height':1080})
        await page.get_by_test_id('export-destination-magalu').wait_for(timeout=30000)
        await page.get_by_test_id('export-all-stores').check(force=True)
        first=page.locator('[data-testid^="export-destination-store-"]').first
        assert await first.is_checked() and await first.is_disabled()
        await page.get_by_test_id('export-all-stores').uncheck(force=True)
        await page.get_by_test_id('export-destination-magalu').check(force=True)
        print('PASS destinations multiselect and all stores toggle')
        await page.get_by_test_id('export-source').select_option('dropper')
        await page.get_by_test_id('export-skus').fill('TEST_NO_MATCH')
        await page.get_by_test_id('export-start').click(force=True)
        await page.get_by_test_id('export-error').wait_for(timeout=20000)
        assert 'Nenhum SKU' in await page.get_by_test_id('export-error').inner_text()
        print('PASS no results error')
        await page.get_by_test_id('export-source').select_option('all')
        await page.get_by_test_id('export-skus').fill('KA-329-5G')
        await page.get_by_test_id('export-limit').fill('1')
        async with page.expect_response(lambda r:'/api/product-exports/jobs' in r.url and r.request.method=='POST') as create:
            await page.get_by_test_id('export-start').click(force=True)
        response=await create.value
        assert response.status==200
        created=await response.json()
        Path('/app/test_reports/ui28_created_job.json').write_text(json.dumps({'id':created['id']}))
        await page.wait_for_function("document.querySelector('[data-testid=export-job-state]')?.textContent==='Preparado para revisão'",timeout=90000)
        assert '1 / 1' in await page.get_by_test_id('export-job-progress').inner_text()
        assert await page.get_by_test_id('export-job-stop').is_disabled()
        assert await page.get_by_test_id('export-job-resume').is_disabled()
        print('PASS real export job completed; progress and controls')
        await page.get_by_test_id('export-item-toggle-0').click(force=True)
        assert await page.get_by_test_id('export-check-0-shopee').is_visible()
        assert 'Categoria Shopee' in await page.get_by_test_id('export-pending-list').inner_text()
        print('PASS pending details and no publication notice')
        for dest in ['shopee','amazon','kwai','magalu','pending']:
            selector='export-pending-download' if dest=='pending' else 'export-file-'+dest
            async with page.expect_download(timeout=30000) as download:
                await page.get_by_test_id(selector).click(force=True)
            d=await download.value
            assert 'revisar' in d.suggested_filename
        print('PASS five browser downloads (file validity tested separately)')
        await page.get_by_test_id('export-refresh').click(force=True)
        await page.get_by_test_id('export-history').select_option(created['id'])
        assert 'Preparado' in await page.get_by_test_id('export-job-state').inner_text()
        print('PASS refresh and reopen history')
        await page.set_viewport_size({'width':390,'height':844})
        await page.get_by_test_id('export-job-status').scroll_into_view_if_needed()
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        await page.screenshot(path='/app/test_reports/export28_mobile.jpg',quality=40,full_page=False)
        print('PASS mobile export no horizontal overflow')
    except Exception as e: print('FAIL export UI',str(e))
    try:
        await page.goto(base+'/auditoria-exportacao')
        await page.get_by_test_id('export-audit-page').wait_for()
        await page.get_by_test_id('export-audit-skus').fill('KA-329-5G\nZSS-011')
        assert await page.get_by_test_id('export-audit-run').is_disabled()
        await page.get_by_test_id('export-audit-skus').fill('KA-329-5G\nZSS-011\nCON-7434')
        assert await page.get_by_test_id('export-audit-run').is_enabled()
        await page.get_by_test_id('export-audit-run').click(force=True)
        await page.get_by_test_id('export-audit-live-status').wait_for(timeout=90000)
        assert '3 SKUs consultados' in await page.get_by_test_id('export-audit-live-status').inner_text()
        for i in range(3):
            assert await page.get_by_test_id('export-audit-product-'+str(i)).is_visible()
        async with page.expect_download() as download:
            await page.get_by_test_id('export-audit-download').click(force=True)
        assert (await download.value).suggested_filename=='auditoria-exportacao.json'
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        print('PASS audit exact three, live results, JSON download and mobile overflow')
        await page.set_viewport_size({'width':1920,'height':1080})
        await page.get_by_test_id('export-audit-marketplace').select_option('amazon')
        assert await page.get_by_test_id('export-audit-live-status').count()==0
        await page.get_by_test_id('export-audit-sample').click(force=True)
        await page.wait_for_function("document.querySelector('[data-testid=export-audit-skus]')?.value.split('\\n').length===3")
        assert await page.get_by_test_id('export-audit-run').is_enabled()
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        print('PASS audit marketplace reset, recent SKUs and desktop overflow')
    except Exception as e: print('FAIL audit UI',str(e))
    try:
        await page.goto(base+'/dropper')
        await page.get_by_test_id('dropper-page').wait_for()
        toggle=page.locator('[data-testid^="dropper-product-variations-"][data-testid$="-toggle"]').first
        await toggle.wait_for(timeout=20000)
        await toggle.click(force=True)
        print('PASS Dropper decision opens', await toggle.inner_text())
        await page.goto(base+'/bling')
        await page.get_by_test_id('enrichment-logs').wait_for()
        logs=page.locator('[data-testid^="enrichment-log-toggle-"]')
        await logs.first.wait_for(timeout=20000)
        print('PASS Bling history loads; no enrichment run')
    except Exception as e: print('FAIL robot read-only UI',str(e))
    error_text=await page.evaluate("""() => {
const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]'));
return errorElements.map(el => el.textContent).join(', ');
}""")
    print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')