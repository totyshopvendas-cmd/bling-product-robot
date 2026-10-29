"""Live audit UI retest; never applies corrections or reconnects OAuth."""
import asyncio
import json
import os
from pathlib import Path
from dotenv import dotenv_values
from playwright.async_api import async_playwright

URL = (os.environ.get('REACT_APP_BACKEND_URL') or dotenv_values('/app/frontend/.env')['REACT_APP_BACKEND_URL']).rstrip('/')


async def review(page):
    results = []
    try:
        await page.set_viewport_size({'width': 1920, 'height': 1080})
        await page.goto(f'{URL}/auditoria-bling')
        await page.get_by_test_id('bling-audit-page').wait_for()
        await page.get_by_test_id('audit-bling-reconnect-alert').wait_for()
        assert await page.get_by_test_id('audit-safe-apply-button').is_disabled()
        assert await page.get_by_test_id('audit-delete-warning').is_visible()
        results.append('PASS disconnected apply disabled and reconnect warning')
        assert await page.get_by_test_id('audit-safe-apply-button').locator('svg.lucide-wand-sparkles, svg.lucide-wand-2').count() == 1
        assert await page.get_by_test_id('audit-safe-apply-button').locator('.animate-spin, svg.lucide-loader-circle, svg.lucide-loader-2').count() == 0
        results.append('PASS disabled apply shows normal Wand icon without spinner')
        status_response = await page.request.get(f'{URL}/api/bling-audit/status')
        status_data = await status_response.json()
        brand_metric = await page.get_by_test_id('audit-brand-count').inner_text()
        assert brand_metric.splitlines()[-1] == str(status_data['counts']['brand_pending'])
        results.append('PASS live brand metric equals brand_pending (empty queue; binding also code-reviewed)')
        initial_response = await page.request.get(f'{URL}/api/bling-audit/issues?limit=500')
        initial_rows = await initial_response.json()
        for kind in ['safe', 'ai', 'delete', 'all']:
            async with page.expect_response(lambda r: '/api/bling-audit/issues?' in r.url and f'kind={kind}' in r.url) as info:
                await page.get_by_test_id('audit-kind-filter').select_option(kind)
            assert (await info.value).status == 200
        results.append('PASS all issue filters')
        async with page.expect_response(lambda r: '/api/bling-audit/status' in r.url) as info:
            await page.get_by_test_id('audit-refresh-button').click(force=True)
        assert (await info.value).status == 200
        results.append('PASS refresh')
        await page.get_by_test_id('audit-max-products-input').fill('0')
        async with page.expect_response(lambda r: '/api/bling-audit/preview/start' in r.url) as info:
            await page.get_by_test_id('audit-preview-button').click(force=True)
        response = await info.value
        assert response.status == 200
        assert response.request.post_data_json == {'full_catalog': True, 'max_products': 1}
        results.append('PASS zero sends max_products=1')
        await page.wait_for_function("() => document.querySelector('[data-testid=\"audit-current-action\"]')?.textContent.includes('reconect')")
        assert await page.get_by_test_id('audit-safe-apply-button').is_disabled()
        after_response = await page.request.get(f'{URL}/api/bling-audit/issues?limit=500')
        assert await after_response.json() == initial_rows
        results.append(f'PASS disconnected preview readable error and queue unchanged ({len(initial_rows)} initial rows)')
        for viewport in [{'width': 1920, 'height': 1080}, {'width': 390, 'height': 844}]:
            await page.set_viewport_size(viewport)
            overflow = await page.evaluate("() => ({document: document.documentElement.scrollWidth > innerWidth, elements: [...document.querySelectorAll('[data-testid]')].filter(e => e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1).map(e => e.dataset.testid)})")
            assert not overflow['document'] and not overflow['elements'], overflow
            assert await page.get_by_test_id('audit-bling-reconnect-alert').is_visible()
            results.append(f'PASS viewport {viewport} no overflow')
        await page.screenshot(path='/app/test_reports/audit_mobile18.jpg', quality=40, full_page=False)
        await page.locator('[data-sonner-toast]').wait_for(state='hidden')
        await page.get_by_test_id('menu-toggle').wait_for(state='visible')
        await page.get_by_test_id('menu-toggle').click(force=True)
        await page.get_by_test_id('nav-auditoria-bling').wait_for(state='visible')
        await page.get_by_test_id('nav-auditoria-bling').click(force=True)
        await page.get_by_test_id('app-sidebar').wait_for(state='hidden')
        results.append('PASS mobile navigation')
        error_text = await page.evaluate("""() => {
        const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]'));
        return errorElements.map(el => el.textContent).join(", ");
        }""")
        print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')
    except Exception as exc:
        results.append(f'FAIL {exc}')
    for result in results:
        print(result)
    Path('/app/test_reports/bling_audit_ui_iteration18.json').write_text(json.dumps(results, indent=2))


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        await review(await browser.new_page())
        await browser.close()


if __name__ == '__main__':
    asyncio.run(main())