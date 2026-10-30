"""Browser-tool body: read-only live UI plus MOCKED reconnect gating."""
SCRIPT = r"""
import json
results=[]
mutations=[]
page.on('request', lambda req: mutations.append(req.url) if '/api/' in req.url and req.method in ['POST','PUT','PATCH','DELETE'] else None)
try:
    await page.set_viewport_size({'width':1920,'height':1080})
    await page.get_by_test_id('bling-audit-page').wait_for(timeout=20000)
    await page.wait_for_timeout(3500)
    for size in [{'width':1920,'height':1080},{'width':390,'height':844}]:
        try:
            await page.set_viewport_size(size)
            body=await page.get_by_test_id('bling-audit-page').inner_text()
            assert 'invalid_token' not in body and 'Unauthorized' not in body
            assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            print('PASS: live readable/no overflow',size)
            results.append(True)
        except Exception as exc:
            print('FAIL: live viewport',size,str(exc))
            results.append(False)
    for kind in ['safe','ai','delete','all']:
        try:
            async with page.expect_response(lambda r: '/api/bling-audit/issues' in r.url and ('kind='+kind) in r.url,timeout=10000) as info:
                await page.get_by_test_id('audit-kind-filter').select_option(kind)
            assert (await info.value).status == 200
            print('PASS: live filter',kind)
            results.append(True)
        except Exception as exc:
            print('FAIL: live filter',kind,str(exc))
            results.append(False)
    try:
        async with page.expect_response(lambda r: '/api/bling-audit/status' in r.url,timeout=10000) as info:
            await page.get_by_test_id('audit-refresh-button').click(force=True)
        assert (await info.value).status == 200
        print('PASS: refresh')
        results.append(True)
        await page.get_by_test_id('audit-max-products-input').fill('23')
        assert await page.get_by_test_id('audit-max-products-input').input_value() == '23'
        print('PASS: editable input without submitting')
        results.append(True)
    except Exception as exc:
        print('FAIL: refresh/input',str(exc))
        results.append(False)
    for connected in [False,True]:
        async def mocked_status(route):
            await route.fulfill(status=200,content_type='application/json',body=json.dumps({'connected':connected,'needs_reconnect':True}))
        await page.route('**/api/bling/status',mocked_status)
        await page.get_by_test_id('audit-refresh-button').click(force=True)
        await page.get_by_test_id('audit-bling-reconnect-alert').wait_for(timeout=10000)
        for size in [{'width':1920,'height':1080},{'width':390,'height':844}]:
            try:
                await page.set_viewport_size(size)
                assert await page.get_by_test_id('audit-preview-button').is_disabled()
                assert await page.get_by_test_id('audit-safe-apply-button').is_disabled()
                message=await page.get_by_test_id('audit-bling-reconnect-alert').inner_text()
                assert 'Configurações' in message and 'reconectado' in message
                assert 'invalid_token' not in message and '401' not in message
                assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                print('PASS: MOCKED needs_reconnect gating',connected,size)
                results.append(True)
                if connected is False and size['width']==390:
                    await page.screenshot(path='/app/test_reports/audit_mobile22.jpg',quality=40,full_page=False)
            except Exception as exc:
                print('FAIL: MOCKED reconnect',connected,size,str(exc))
                results.append(False)
        await page.unroute('**/api/bling/status',mocked_status)
    await page.get_by_test_id('audit-refresh-button').click(force=True)
    error_text=await page.evaluate('''() => { const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]')); return errorElements.map(el => el.textContent).join(', '); }''')
    print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')
    assert not mutations, mutations
    print('PASS: no application API mutations')
    results.append(True)
except Exception as exc:
    print('FAIL: UI execution',str(exc))
    results.append(False)
print('RESULTS:',sum(results),'/',len(results),'passed; API mutations:',mutations)
"""