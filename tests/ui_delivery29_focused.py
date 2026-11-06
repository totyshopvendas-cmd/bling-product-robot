"""Read-only UI: ONLY logs/stats responses MOCKED; audit uses real GET-only Bling reads."""
import json
import traceback
from urllib.parse import urlsplit


async def run(page, audit=True):
    parsed=urlsplit(page.url)
    base=f'{parsed.scheme}://{parsed.netloc}'
    plan={'status':'review','created':2,'applied':True,'stock_confirmed':False,
          'reason':'2 filhos criados; criação ou estoque não concluído. Revisão necessária, sem nova tentativa automática.',
          'stock_errors':['Saldo 2 não confirmado para Azul.','Depósito não localizado para zerar saldo do pai.'],
          'analysis':{'axes':[{'axis':'Cor','blocked':False,'should_create':True,'decision_reason':'Opções explícitas do fornecedor',
                                'options':[{'value':'Azul','stock':2},{'value':'Verde','stock':0}]}]}}
    logs=[{'id':'TEST_PARTIAL29','sku':'TEST_KA-329-5G','status':'partial',
           'message':'enriquecimento parcial: variações requerem revisão',
           'created_at':'2026-02-15T12:00:00Z','product_id':12345678901,'category_id':12345,
           'short_description':'TEST descrição local MOCKADA','bullets':['TEST bullet local'],
           'variation_plan':plan,'supplier':'TEST fornecedor','stores':{'Shopee':'TEST revisão'}}]
    async def mock_logs(route):
        await route.fulfill(status=200,content_type='application/json',body=json.dumps(logs))
    async def mock_stats(route):
        await route.fulfill(status=200,content_type='application/json',body=json.dumps({'total':1,'success':0,'errors':0,'not_found':0}))
    writes=[]
    page.on('request',lambda request: writes.append(request.url) if request.method not in ('GET','HEAD','OPTIONS') and '/api/' in request.url and '/api/export-audit/report' not in request.url else None)
    await page.route('**/api/bling/enrichment/logs**',mock_logs)
    await page.route('**/api/bling/enrichment/stats',mock_stats)
    try:
        await page.set_viewport_size({'width':1920,'height':800})
        await page.reload(wait_until='domcontentloaded')
        row=page.get_by_test_id('enrichment-log-toggle-TEST_PARTIAL29')
        await row.wait_for(timeout=20000)
        assert 'revisão' in (await row.inner_text()).casefold(), await row.inner_text()
        print('PASS MOCKED partial history label loaded')
        await row.click(force=True)
        decision=page.get_by_test_id('enrichment-variation-decision-TEST_PARTIAL29-toggle')
        await decision.click(force=True)
        reason=page.get_by_test_id('enrichment-variation-decision-TEST_PARTIAL29-reason')
        assert '2 filhos criados' in await reason.inner_text()
        stock_error=page.get_by_test_id('enrichment-variation-decision-TEST_PARTIAL29-stock-error-0')
        assert await stock_error.is_visible()
        assert 'Saldo 2' in await stock_error.inner_text()
        assert 'Depósito' in await page.get_by_test_id('enrichment-variation-decision-TEST_PARTIAL29-stock-error-1').inner_text()
        assert 'Esgotado' in await page.get_by_test_id('enrichment-variation-decision-TEST_PARTIAL29-Cor-option-1').inner_text()
        await reason.scroll_into_view_if_needed()
        await page.evaluate("window.scrollBy(0,200)")
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth'), await page.evaluate('({width:innerWidth,scroll:document.documentElement.scrollWidth})')
        await page.screenshot(path='/app/test_reports/browser29_history_desktop.jpeg',quality=40,full_page=False)
        print('PASS MOCKED partial history expands; stock_errors and partial created count visible; desktop1920x800 no overflow')
        await page.set_viewport_size({'width':390,'height':844})
        await decision.scroll_into_view_if_needed()
        assert await stock_error.is_visible()
        width=await page.evaluate('({actual:document.documentElement.scrollWidth,expected:innerWidth})')
        assert width['actual']<=width['expected'],width
        await page.screenshot(path='/app/test_reports/browser29_history_mobile.jpeg',quality=40,full_page=False)
        print('PASS MOCKED partial history mobile390x844 no overflow')
        geometry=await row.evaluate("""el => {
const sku=el.querySelector('.font-mono.text-sm');
const date=el.querySelector('.flex-shrink-0');
const range=document.createRange();range.selectNodeContents(sku);
const d=date.getBoundingClientRect();
return {dateLeft:d.left,skuTextRects:Array.from(range.getClientRects()).map(r=>({left:r.left,right:r.right,top:r.top,bottom:r.bottom})),dateTop:d.top,dateBottom:d.bottom};
}""")
        overlaps=any(r['right']>geometry['dateLeft'] and r['top']<geometry['dateBottom'] and r['bottom']>geometry['dateTop'] for r in geometry['skuTextRects'])
        print('MOBILE_HISTORY_HEADER',json.dumps({'text_overlaps_timestamp':overlaps,'geometry':geometry}))
        await row.click(force=True)
        assert not await decision.is_visible()
        print('PASS partial history collapses')
    except Exception as e:
        print('FAIL partial history',repr(e))
        traceback.print_exc()
        await page.screenshot(path='/app/test_reports/browser29_history_failure.jpeg',quality=40,full_page=False)
    finally:
        await page.unroute('**/api/bling/enrichment/logs**',mock_logs)
        await page.unroute('**/api/bling/enrichment/stats',mock_stats)
    if not audit:
        assert writes==[],writes
        print('PASS no enrich, robot, supplier or stock writes submitted')
        return
    try:
        await page.set_viewport_size({'width':1920,'height':800})
        await page.goto(base+'/auditoria-exportacao',wait_until='domcontentloaded')
        await page.get_by_test_id('export-audit-skus').fill('KA-329-5G\nZSS-011\nCON-7434')
        await page.get_by_test_id('export-audit-marketplace').select_option('magalu')
        async with page.expect_response(lambda r:'/api/export-audit/report' in r.url,timeout=120000) as result:
            await page.get_by_test_id('export-audit-run').click(force=True)
        response=await result.value
        assert response.status==200
        report=await response.json()
        assert report['read_only'] is True and report['complete_live_comparison'] is True
        assert len(report['products'])==3 and all(p['rows'] for p in report['products'])
        await page.get_by_test_id('export-audit-source-0').wait_for(timeout=10000)
        for i in range(3):
            assert 'Bling' in await page.get_by_test_id(f'export-audit-source-{i}').inner_text()
        fields=report['products'][0]['rows'][0]['fields']
        for index,field in enumerate(fields):
            selector=page.get_by_test_id(f'export-audit-field-0-0-{index}')
            assert field['detail_origin'] in await selector.inner_text()
            if field['sheet_column']: assert field['sheet_column'] in await selector.inner_text()
        await page.get_by_test_id('export-audit-row-0-0').scroll_into_view_if_needed()
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        await page.screenshot(path='/app/test_reports/browser29_audit_desktop.jpeg',quality=40,full_page=False)
        print('PASS REAL Magalu audit 3SKUs source/origin labels and coordinates; desktop1920x800 no overflow')
        await page.set_viewport_size({'width':390,'height':844})
        await page.get_by_test_id('export-audit-source-0').scroll_into_view_if_needed()
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        assert 'PRODUTO!' in await page.get_by_test_id('export-audit-field-0-0-0').inner_text()
        await page.screenshot(path='/app/test_reports/browser29_audit_mobile.jpeg',quality=40,full_page=False)
        print('PASS REAL audit mobile390x844 no overflow')
        assert writes==[],writes
        print('PASS no enrich, robot, supplier or stock writes submitted')
    except Exception as e:
        print('FAIL REAL audit',repr(e))
    error_text=await page.evaluate("""() => {
const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]'));
return errorElements.map(el => el.textContent).join(', ');
}""")
    print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')