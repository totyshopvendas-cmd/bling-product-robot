"""Reusable real-API audit UI check; never clicks safe-apply or reconnects OAuth."""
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
        await page.set_viewport_size({'width': 1920, 'height': 800})
        await page.goto(f'{URL}/auditoria-bling')
        await page.get_by_test_id('bling-audit-page').wait_for()
        for testid in ['bling-audit-metrics', 'audit-scanned-count', 'audit-brand-count', 'audit-ai-count', 'audit-delete-count', 'audit-applied-count', 'audit-delete-warning', 'audit-safe-apply-button']:
            assert await page.get_by_test_id(testid).is_visible()
        print('PASS metrics and safety warning')
        for kind in ['safe', 'ai', 'delete', 'all']:
            async with page.expect_response(lambda r: '/api/bling-audit/issues?' in r.url and f'kind={kind}' in r.url) as info:
                await page.get_by_test_id('audit-kind-filter').select_option(kind)
            assert (await info.value).status == 200
        print('PASS filters')
        async with page.expect_response(lambda r: '/api/bling-audit/status' in r.url) as info:
            await page.get_by_test_id('audit-refresh-button').click(force=True)
        assert (await info.value).status == 200
        await page.get_by_test_id('audit-max-products-input').fill('1')
        async with page.expect_response(lambda r: '/api/bling-audit/preview/start' in r.url) as info:
            await page.get_by_test_id('audit-preview-button').click(force=True)
        response = await info.value
        assert response.status == 200
        assert response.request.post_data_json == {'full_catalog': True, 'max_products': 1}
        await page.wait_for_function("() => document.querySelector('[data-testid=\"audit-current-action\"]')?.textContent.includes('reconect')")
        print('PASS disconnected preview error')
        await page.wait_for_function("() => !document.querySelector('[data-testid=\"audit-preview-button\"]').disabled")
        for viewport in [{'width': 1920, 'height': 800}, {'width': 390, 'height': 844}]:
            await page.set_viewport_size(viewport)
            if viewport['width'] == 390:
                await page.get_by_test_id('menu-toggle').click(force=True)
                await page.get_by_test_id('nav-auditoria-bling').wait_for(state='visible')
                await page.get_by_test_id('nav-auditoria-bling').click(force=True)
                await page.get_by_test_id('app-sidebar').wait_for(state='hidden')
            overflow = await page.evaluate("() => ({document: document.documentElement.scrollWidth > innerWidth, elements: [...document.querySelectorAll('[data-testid]')].filter(e => e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1).map(e => e.dataset.testid)})")
            assert not overflow['document'] and not overflow['elements'], overflow
            results.append({'viewport': viewport, 'overflow': overflow})
            print('PASS viewport', viewport)
        error_text = await page.evaluate("""() => {
        const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]'));
        return errorElements.map(el => el.textContent).join(", ");
        }""")
        print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')
    except Exception as exc:
        results.append({'passed': False, 'error': str(exc)})
        print('FAIL UI:', str(exc))
    Path('/app/test_reports/bling_audit_ui_iteration16.json').write_text(json.dumps(results, indent=2))


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        await review(await browser.new_page())
        await browser.close()


if __name__ == '__main__':
    asyncio.run(main())