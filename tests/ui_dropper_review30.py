"""Focused fixed-state UI checks; ALL API requests browser-only MOCKED, no real login/writes."""
import json


async def run(page):
    await page.set_viewport_size({'width':1920,'height':1080})
    state={'state':'idle','credentials':{'username_set':True,'password_set':True},'chromium':{'installed':True},'last_preview':[], 'historical_result':False}
    products=[{'sku':'TEST_UNKNOWN','stock':None,'raw_title':'TEST_Unknown source stock','raw_description':'TEST','images':[]}]
    calls=[]; failed_poll=[False]
    async def api(route):
        req=route.request
        if req.method!='GET':
            calls.append((req.url,req.post_data_json))
            if req.url.endswith('/dropper/login-test'):
                return await route.fulfill(status=200,json={'ok':False,'url_after_login':None})
            if req.url.endswith('/dropper/import/start'):
                return await route.fulfill(status=200,json={'ok':True,'started':True})
            return await route.abort()
        if '/dropper/status' in req.url:
            return await route.fulfill(status=503,json={'detail':'TEST poll failed'}) if failed_poll[0] else await route.fulfill(status=200,json=state)
        if '/dropper/products' in req.url: return await route.fulfill(status=200,json=products)
        return await route.fulfill(status=200,json={})
    await page.route('**/api/**',api)
    await page.reload(wait_until='domcontentloaded')
    results=[]
    async def check(name,fn):
        try:
            await fn(); results.append({'name':name,'passed':True}); print('PASS:',name)
        except Exception as exc:
            results.append({'name':name,'passed':False,'error':str(exc)}); print('FAIL:',name,repr(exc))

    async def stock():
        await page.get_by_test_id('dropper-page').wait_for(timeout=20000)
        await page.get_by_test_id('dropper-product-TEST_UNKNOWN').wait_for(timeout=10000)
        assert await page.get_by_test_id('dropper-source-stock-TEST_UNKNOWN').inner_text()=='Estoque não informado'
    await check('Unknown stock is not zero',stock)

    async def controls():
        await page.get_by_test_id('dropper-limit-input').fill('2')
        await page.get_by_test_id('dropper-sku-filter').fill('proddp2404; PRODDP2439')
        await page.get_by_test_id('dropper-repair-button').click(force=True)
        await page.wait_for_timeout(300)
        assert calls[-1][1]=={'max_products':2,'dry_run':True,'skus':['PRODDP2404','PRODDP2439'],'repair_only':True}
        await page.get_by_test_id('dropper-dry-run-toggle').uncheck()
        assert await page.get_by_test_id('dropper-import-button').inner_text()=='Cadastrar e completar'
        assert await page.get_by_test_id('dropper-repair-button').inner_text()=='Corrigir cadastrados'
        await page.get_by_test_id('dropper-import-button').click(force=True)
        await page.wait_for_timeout(300)
        assert calls[-1][1]['dry_run'] is False and calls[-1][1]['repair_only'] is False
        await page.get_by_test_id('dropper-dry-run-toggle').check()
    await check('Dry/real controls and SKU contracts MOCKED',controls)

    async def login():
        await page.get_by_test_id('dropper-login-test-button').click(force=True)
        await page.locator('[data-sonner-toast][data-type="error"]').filter(has_text='A operação não foi confirmada pelo fornecedor.').wait_for(timeout=5000)
        assert await page.locator('[data-sonner-toast]').filter(has_text='Login Dropper validado').count()==0
    await check('False200 login shows error, no green success MOCKED',login)

    async def history():
        state.update(historical_result=True,result_updated_at='2026-02-01T12:00:00Z',last_preview=[{'sku':'TEST_HISTORY','action':'would_repair','photos':6,'image_urls':[f'https://example.org/TEST_{i}.jpg' for i in range(6)]}])
        await page.get_by_test_id('dropper-refresh-button').click(force=True)
        await page.get_by_test_id('dropper-historical-date').wait_for(timeout=5000)
        assert 'Não representa uma nova conferência.' in await page.get_by_test_id('dropper-historical-date').inner_text()
        assert await page.get_by_test_id('dropper-preview-photos-TEST_HISTORY').locator('a').count()==6
        assert await page.get_by_test_id('dropper-preview-photos-TEST_HISTORY-open-0').get_attribute('href')=='https://example.org/TEST_0.jpg'
    await check('Historical timestamp and six gallery links MOCKED',history)

    async def polling():
        failed_poll[0]=True
        await page.get_by_test_id('dropper-refresh-button').click(force=True)
        await page.get_by_test_id('dropper-load-error').wait_for(timeout=5000)
        assert 'desatualizados' in await page.get_by_test_id('dropper-load-error').inner_text()
        failed_poll[0]=False
        await page.get_by_test_id('dropper-refresh-button').click(force=True)
        await page.get_by_test_id('dropper-load-error').wait_for(state='hidden',timeout=5000)
    await check('Poll error visible and recovery clears warning MOCKED',polling)

    async def running():
        state.update(state='running',last_preview=[],historical_result=False)
        await page.get_by_test_id('dropper-refresh-button').click(force=True)
        await page.wait_for_timeout(300)
        for tid in ['dropper-login-test-button','dropper-scrape-button','dropper-supplier-button','dropper-import-button','dropper-repair-button']:
            assert await page.get_by_test_id(tid).is_disabled()
        assert await page.get_by_test_id('dropper-stop-button').is_enabled()
        assert await page.get_by_test_id('dropper-preview-card').count()==0
        await page.set_viewport_size({'width':390,'height':844})
        assert not await page.evaluate('document.documentElement.scrollWidth > window.innerWidth')
    await check('Running controls, stale-preview removal, mobile overflow MOCKED',running)
    error_text = await page.evaluate("""() => { const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]')); return errorElements.map(el => el.textContent).join(", "); }""")
    print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')
    print('UI_RESULTS_JSON:',json.dumps(results))