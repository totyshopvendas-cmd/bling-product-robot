"""Read-only UI follow-up with explicit waits and cached Dropper dry-run only."""
async def run(page):
    base=page.url.split('/auditoria-exportacao')[0].rstrip('/')
    try:
        await page.set_viewport_size({'width':1920,'height':1080})
        await page.get_by_test_id('export-audit-marketplace').select_option('amazon')
        async with page.expect_response(lambda r:'/api/export-audit/sample-skus' in r.url) as response:
            await page.get_by_test_id('export-audit-sample').click(force=True)
        assert (await response.value).status==200
        await page.wait_for_function("document.querySelector('[data-testid=export-audit-run]')?.disabled===false")
        assert len((await page.get_by_test_id('export-audit-skus').input_value()).splitlines())==3
        await page.get_by_test_id('export-audit-run').click(force=True)
        await page.get_by_test_id('export-audit-live-status').wait_for(timeout=90000)
        print('PASS audit recent SKUs and Amazon comparison')
        await page.get_by_test_id('export-audit-marketplace').select_option('magalu')
        await page.wait_for_function("!document.querySelector('[data-testid=export-audit-live-status]')")
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        print('PASS marketplace change clears old results; no desktop overflow')
        await page.route('**/api/export-audit/sample-skus',lambda route:route.abort())
        await page.get_by_test_id('export-audit-sample').click(force=True)
        await page.get_by_test_id('export-audit-error').wait_for()
        assert 'Não foi possível' in await page.get_by_test_id('export-audit-error').inner_text()
        await page.unroute('**/api/export-audit/sample-skus')
        await page.get_by_test_id('export-audit-sample').click(force=True)
        await page.wait_for_function("document.querySelector('[data-testid=export-audit-run]')?.disabled===false")
        assert await page.get_by_test_id('export-audit-error').count()==0
        print('PASS audit network error and recovery (request aborted; response not mocked)')
    except Exception as e: print('FAIL audit follow-up',repr(e))
    try:
        await page.goto(base+'/dropper')
        await page.get_by_test_id('dropper-page').wait_for()
        await page.locator('[data-testid^="dropper-product-variations-"][data-testid$="-toggle"]').first.wait_for(timeout=20000)
        await page.get_by_test_id('dropper-limit-input').fill('1')
        assert await page.get_by_test_id('dropper-dry-run-toggle').is_checked()
        await page.get_by_test_id('dropper-import-button').click(force=True)
        await page.get_by_test_id('dropper-preview-card').wait_for(timeout=90000)
        toggle=page.locator('[data-testid^="dropper-preview-variations-"][data-testid$="-toggle"]').first
        await toggle.click(force=True)
        assert await toggle.is_visible()
        print('PASS cached Dropper dry-run decision',await toggle.inner_text())
        await page.set_viewport_size({'width':390,'height':844})
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        print('PASS mobile Dropper no overflow')
        await page.goto(base+'/bling')
        logs=page.locator('[data-testid^="enrichment-log-toggle-"]')
        await logs.first.wait_for(timeout=20000)
        await logs.first.click(force=True)
        decisions=page.locator('[data-testid^="enrichment-variation-decision-"][data-testid$="-toggle"]')
        print('Bling first historic log decision count',await decisions.count())
        if await decisions.count():
            await decisions.first.click(force=True)
            print('PASS historic robot decision opens')
        else: print('NOT TESTED historic decision rendering: first legacy log contains no saved plan')
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        print('PASS mobile Bling history no overflow; no enrich submitted')
    except Exception as e: print('FAIL cached robot follow-up',repr(e))
    error_text=await page.evaluate("""() => {
const errorElements=Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]'));
return errorElements.map(el=>el.textContent).join(', ');
}""")
    print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')