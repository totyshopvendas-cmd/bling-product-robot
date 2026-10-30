"""Browser-tool script body; real read-only UI, then MOCKED connection-only scenarios."""
SCRIPT = r"""
import json
from urllib.parse import urlsplit
results=[]
mutations=[]
page.on('request', lambda req: mutations.append(req.url) if '/api/' in req.url and req.method in ['POST','PUT','PATCH','DELETE'] else None)
try:
    await page.set_viewport_size({'width':1920,'height':800})
    await page.get_by_test_id('bling-audit-page').wait_for(timeout=20000)
    base=urlsplit(page.url)
    response=await page.request.get(base.scheme+'://'+base.netloc+'/api/bling/status')
    connection=await response.json()
    print('LIVE CONNECTION:',json.dumps({k:connection.get(k) for k in ['connected','needs_reconnect','updated_at']}))
    await page.wait_for_timeout(3500)
    for size in [{'width':1920,'height':800},{'width':390,'height':844}]:
        await page.set_viewport_size(size)
        await page.wait_for_timeout(300)
        try:
            print('BUTTON STATE:',size,await page.get_by_test_id('audit-preview-button').is_disabled(),await page.get_by_test_id('audit-safe-apply-button').is_disabled())
            if connection.get('connected') is False or connection.get('needs_reconnect'):
                assert await page.get_by_test_id('audit-preview-button').is_disabled()
                assert await page.get_by_test_id('audit-safe-apply-button').is_disabled()
                assert await page.get_by_test_id('audit-bling-reconnect-alert').is_visible()
            body=await page.get_by_test_id('bling-audit-page').inner_text()
            assert 'invalid_token' not in body and '401: {' not in body
            assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            print('PASS: live state/no raw JSON/no horizontal overflow',size)
            results.append({'check':'live-state-message-overflow','viewport':size,'passed':True})
        except Exception as e:
            print('FAIL: state/message/layout',size,str(e))
            results.append({'check':'live-state-message-overflow','viewport':size,'passed':False,'error':str(e)})
    for kind in ['safe','ai','delete','all']:
        try:
            async with page.expect_response(lambda r: '/api/bling-audit/issues' in r.url and ('kind='+kind) in r.url,timeout=10000) as info:
                await page.get_by_test_id('audit-kind-filter').select_option(kind)
            assert (await info.value).status == 200
            print('PASS: filter',kind)
            results.append({'check':'filter-'+kind,'passed':True})
        except Exception as e:
            print('FAIL: filter',kind,str(e))
            results.append({'check':'filter-'+kind,'passed':False})
    async with page.expect_response(lambda r: '/api/bling-audit/status' in r.url,timeout=10000) as info:
        await page.get_by_test_id('audit-refresh-button').click(force=True)
    assert (await info.value).status == 200
    results.append({'check':'refresh','passed':True})
    print('PASS: refresh')
    await page.get_by_test_id('audit-max-products-input').fill('1')
    assert await page.get_by_test_id('audit-max-products-input').input_value() == '1'
    results.append({'check':'input','passed':True})
    print('PASS: input editable; no preview submitted')
    for connected in [False,True]:
        async def mocked_status(route):
            await route.fulfill(status=200,content_type='application/json',body=json.dumps({'connected':connected,'needs_reconnect':True}))
        await page.route('**/api/bling/status',mocked_status)
        await page.get_by_test_id('audit-refresh-button').click(force=True)
        await page.get_by_test_id('audit-bling-reconnect-alert').wait_for(timeout=10000)
        await page.wait_for_timeout(200)
        assert await page.get_by_test_id('audit-preview-button').is_disabled()
        assert await page.get_by_test_id('audit-safe-apply-button').is_disabled()
        assert 'Configurações' in await page.get_by_test_id('audit-bling-reconnect-alert').inner_text()
        assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        print('PASS: MOCKED needs_reconnect gate, connected=',connected)
        results.append({'check':'MOCKED-reconnect-'+str(connected),'passed':True})
        if connected is False:
            await page.screenshot(path='/app/test_reports/audit_mobile20.jpg',quality=40,full_page=False)
        await page.unroute('**/api/bling/status',mocked_status)
    await page.get_by_test_id('audit-refresh-button').click(force=True)
    error_text=await page.evaluate('''() => { const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]')); return errorElements.map(el => el.textContent).join(', '); }''')
    print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')
    print('Mutation requests:',mutations)
    assert not mutations
    results.append({'check':'no-mutations','passed':True})
except Exception as e:
    print('FAIL: overall UI execution',str(e))
    results.append({'check':'execution','passed':False,'error':str(e)})
print('RESULTS:',json.dumps(results))
"""