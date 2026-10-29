"""Public Dropper regression: safe dry-runs, one login retry, no supplier or paid AI calls."""
import asyncio
import json
import os
from pathlib import Path
from dotenv import load_dotenv
from playwright.async_api import async_playwright, expect

load_dotenv(Path('/app/frontend/.env'))
RESULTS = []

async def check(name, action):
    try:
        await action()
        RESULTS.append({'name': name, 'passed': True})
        print('PASS:', name)
    except Exception as exc:
        RESULTS.append({'name': name, 'passed': False, 'error': str(exc)})
        print('FAIL:', name, str(exc))

async def review(page):
    errors = []
    page.on('pageerror', lambda err: errors.append(str(err)))
    await page.set_viewport_size({'width': 1920, 'height': 1080})
    await page.goto(os.environ['REACT_APP_BACKEND_URL'].rstrip('/') + '/dropper')
    async def initial():
        await page.get_by_test_id('dropper-state-status').get_by_text('Ocioso', exact=True).wait_for(timeout=15000)
        assert await page.locator('[data-testid^="dropper-product-PRODDP"]').count() == 5
        assert await page.get_by_test_id('dropper-dry-run-toggle').is_checked()
        await page.get_by_test_id('dropper-preview-card').wait_for(timeout=10000)
        text = await page.get_by_test_id('dropper-preview-PRODDP2023').inner_text()
        assert 'Marca Dropping' in text and 'R$' in text and 'Lancheira' in text
    await check('Cached products and Bling brand/price/name preview', initial)

    async def limits_labels():
        for value, expected in [('3', '3'), ('21', '20'), ('-2', '1')]:
            await page.get_by_test_id('dropper-limit-input').fill(value)
            assert await page.get_by_test_id('dropper-scrape-button').inner_text() == f'Capturar {expected} produtos'
    await check('Capture selected/clamped button labels', limits_labels)

    async def dryrun_clamp():
        await page.get_by_test_id('dropper-limit-input').fill('21')
        await expect(page.get_by_test_id('dropper-import-button')).to_be_enabled()
        async with page.expect_response(lambda r: '/api/dropper/import/start' in r.url, timeout=20000) as pending:
            await page.get_by_test_id('dropper-import-button').click(force=True)
        response = await pending.value
        assert response.request.post_data_json == {'max_products': 20, 'dry_run': True}
        assert response.status == 200
        await page.wait_for_timeout(3500)
        await page.get_by_test_id('dropper-state-status').get_by_text('Ocioso', exact=True).wait_for(timeout=30000)
        assert '5' in await page.get_by_test_id('dropper-success-count').inner_text()
        assert await page.get_by_test_id('dropper-page').is_visible()
        assert await page.locator('[data-testid^="dropper-preview-PRODDP"]').count() == 5
        assert not errors, errors
    await check('Limit 21 clamps request to 20 without React crash; five dry-run results', dryrun_clamp)

    async def zero():
        await page.get_by_test_id('dropper-limit-input').fill('0')
        assert await page.get_by_test_id('dropper-scrape-button').inner_text() == 'Capturar 1 produtos'
    await check('Zero limit clamps to minimum one', zero)

    async def validation():
        await page.get_by_test_id('dropper-limit-input').fill('1.5')
        await expect(page.get_by_test_id('dropper-import-button')).to_be_enabled()
        async with page.expect_response(lambda r: '/api/dropper/import/start' in r.url) as pending:
            await page.get_by_test_id('dropper-import-button').click(force=True)
        assert (await pending.value).status == 422
        await page.wait_for_timeout(800)
        assert await page.get_by_test_id('dropper-page').is_visible()
        assert not errors, errors
        assert await page.locator('[data-sonner-toast]').count() > 0
        print('Validation toast:', await page.locator('[data-sonner-toast]').all_text_contents())
    await check('Real 422 detail normalization leaves React mounted', validation)
    await page.get_by_test_id('dropper-limit-input').fill('5')

    async def login():
        await expect(page.get_by_test_id('dropper-login-test-button')).to_be_enabled()
        async with page.expect_response(lambda r: '/api/dropper/login-test' in r.url, timeout=90000) as pending:
            await page.get_by_test_id('dropper-login-test-button').click(force=True)
        response = await pending.value
        data = await response.json()
        await page.wait_for_timeout(300)
        print('Login retry:', data, 'toasts:', await page.locator('[data-sonner-toast]').all_text_contents())
        assert data['ok'] is True, 'Supplier login failed; UI nevertheless displays login success'
    await check('Login retry and truthful feedback', login)

    async def desktop():
        assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        overflow = await page.evaluate('''() => [...document.querySelectorAll('[data-testid]')].filter(e => e.clientWidth && e.scrollWidth > e.clientWidth + 2).map(e => e.dataset.testid)''')
        assert not overflow, overflow
        await page.screenshot(path='/tmp/dropper_desktop15.jpg', quality=40, full_page=False)
    await check('Desktop no document/component overflow', desktop)

    async def mobile():
        await page.set_viewport_size({'width': 390, 'height': 844})
        assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        overflow = await page.evaluate('''() => [...document.querySelectorAll('[data-testid]')].filter(e => e.clientWidth && e.scrollWidth > e.clientWidth + 2).map(e => e.dataset.testid)''')
        assert not overflow, overflow
        await page.get_by_test_id('menu-toggle').click(force=True)
        await expect(page.get_by_test_id('nav-robo')).to_be_visible(timeout=5000)
        await page.get_by_test_id('nav-robo').click(force=True)
        await page.wait_for_url('**/robo')
        await page.get_by_test_id('menu-toggle').click(force=True)
        await expect(page.get_by_test_id('nav-dropper')).to_be_visible(timeout=5000)
        await page.get_by_test_id('nav-dropper').click(force=True)
        await page.wait_for_url('**/dropper')
        await page.get_by_test_id('dropper-preview-card').wait_for(timeout=10000)
        await page.screenshot(path='/tmp/dropper_mobile15.jpg', quality=40, full_page=False)
    await check('Mobile overflow and JohnDrop/Dropper navigation', mobile)
    error_text = await page.evaluate("""() => {
        const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]'));
        return errorElements.map(el => el.textContent).join(', ');
    }""")
    print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')
    response = await page.request.get(os.environ['REACT_APP_BACKEND_URL'].rstrip('/') + '/api/robot/logs?limit=100')
    if response.ok:
        print('Dropper job logs:', [r.get('message') for r in await response.json() if 'Dropper' in r.get('message', '')][:20])
    Path('/app/test_reports/dropper_ui_iteration15.json').write_text(json.dumps(RESULTS, indent=2))

async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, args=['--no-sandbox'])
        try:
            await review(await browser.new_page())
        finally:
            await browser.close()

if __name__ == '__main__':
    asyncio.run(main())