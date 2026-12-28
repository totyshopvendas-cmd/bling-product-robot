"""Public UI checks; TRIMPRO endpoints MOCKED, analyzer is read-only real API."""
import asyncio
import json
from pathlib import Path
from dotenv import dotenv_values
from playwright.async_api import async_playwright

BASE = dotenv_values('/app/frontend/.env')['REACT_APP_BACKEND_URL'].rstrip('/')
OUT = Path('/app/test_reports')

async def main():
    results = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path='/pw-browsers/chromium_headless_shell-1223/chrome-linux/headless_shell',
            headless=True, args=['--no-sandbox', '--disable-dev-shm-usage'])
        context = await browser.new_context(viewport={'width':1920,'height':1080}, service_workers='block')
        page = await context.new_page()
        state = {'configured':True, 'get_error':False, 'post_error':False, 'posts':0}
        release = asyncio.Event()
        page_errors = []
        page.on('pageerror', lambda error: page_errors.append(str(error)))
        async def route_api(route):
            request = route.request
            if request.url.endswith('/trimpro/status'):
                if state['get_error']:
                    return await route.fulfill(status=503, json={'detail':'TEST unavailable'})
                return await route.fulfill(json={'configured':state['configured'], 'authenticated':False,
                    'execution_enabled':False, 'message':'TEST_MOCK acesso recusado'})
            if request.url.endswith('/trimpro/login-test'):
                state['posts'] += 1
                await release.wait()
                if state['post_error']:
                    return await route.fulfill(status=429, json={'detail':'TEST aguarde um minuto'})
                return await route.fulfill(json={'configured':True, 'authenticated':True, 'execution_enabled':False,
                    'message':'TEST_MOCK Login confirmado. Cadastro ainda bloqueado.'})
            if request.url.endswith('/variations/analyze') and request.method == 'POST':
                return await route.continue_()
            if request.url.endswith('/robot/status'):
                return await route.fulfill(json={'state':'idle'})
            if request.url.endswith('/activity/overview'):
                return await route.fulfill(json={'notifications':[]})
            return await route.abort()
        await context.route('**/api/**', route_api)
        async def check(name, action):
            try:
                await action()
                results.append({'name':name,'passed':True})
                print('PASS',name)
            except Exception as exc:
                results.append({'name':name,'passed':False,'error':str(exc)})
                print('FAIL',name,str(exc))
        async def initial():
            await page.goto(BASE+'/trimpro')
            await page.get_by_test_id('trimpro-access-status').wait_for()
            assert 'não estão disponíveis' in await page.get_by_test_id('trimpro-pending-message').inner_text()
            assert await page.get_by_test_id('trimpro-verify-button').is_enabled()
            assert await page.get_by_test_id('nav-trimpro').count() == 1
            assert await page.locator('[data-testid="nav-dropper"]').count() == 0
        await check('TRIMPRO load, incomplete-flow warning and replaced navigation', initial)
        async def verify():
            await page.get_by_test_id('trimpro-verify-button').click()
            await page.get_by_test_id('trimpro-verify-button').filter(has_text='Verificando').wait_for()
            assert await page.get_by_test_id('trimpro-verify-button').is_disabled()
            assert state['posts'] == 1
            release.set()
            await page.get_by_test_id('trimpro-access-status').filter(has_text='Login confirmado').wait_for()
            assert 'bloqueado' in await page.get_by_test_id('trimpro-access-status').inner_text()
            assert await page.get_by_test_id('trimpro-verify-button').is_enabled()
        await check('MOCKED verification sends once, disables while loading, keeps execution blocked',verify)
        async def rejected():
            state['post_error'] = True
            await page.get_by_test_id('trimpro-verify-button').click()
            await page.get_by_test_id('trimpro-error').wait_for()
            assert 'aguarde um minuto' in await page.get_by_test_id('trimpro-error').inner_text()
            assert await page.get_by_test_id('trimpro-verify-button').is_enabled()
        await check('MOCKED 429 error and recovery',rejected)
        async def unconfigured():
            state['configured'] = False
            await page.reload()
            await page.get_by_test_id('trimpro-credentials-status').filter(has_text='não configuradas').wait_for()
            assert await page.get_by_test_id('trimpro-verify-button').is_disabled()
        await check('MOCKED missing credentials disables login',unconfigured)
        async def unavailable():
            state['get_error'] = True
            await page.reload()
            await page.get_by_test_id('trimpro-error').wait_for()
            assert 'Não foi possível consultar' in await page.get_by_test_id('trimpro-error').inner_text()
            assert await page.get_by_test_id('trimpro-verify-button').is_disabled()
            assert await page.get_by_test_id('trimpro-credentials-status').inner_text() == 'Status da conexão indisponível'
            posts_before = state['posts']
            state.update(get_error=False,configured=True)
            await page.get_by_test_id('trimpro-refresh-status-button').click()
            await page.get_by_test_id('trimpro-credentials-status').filter(has_text='Credenciais salvas').wait_for()
            assert await page.get_by_test_id('trimpro-verify-button').is_enabled()
            assert state['posts'] == posts_before
        await check('MOCKED initial status failure is visible and prevents login',unavailable)
        async def analyzer():
            await page.goto(BASE+'/variacoes')
            await page.get_by_test_id('variation-description-input').fill('Cores: Azul (08 und), Verde (esgotado).')
            await page.get_by_test_id('variation-analyze-button').click()
            await page.get_by_test_id('variation-result-card').wait_for()
            assert 'Cor' in await page.get_by_test_id('variation-summary').inner_text()
            assert await page.get_by_test_id('variation-option-stock-cor-azul').inner_text() == '8 un'
            assert await page.get_by_test_id('variation-option-stock-cor-verde').inner_text() == 'estoque 0'
            await page.get_by_test_id('variation-description-input').fill('Cores: Azul, Verde. As cores são enviadas aleatoriamente conforme disponibilidade em estoque.')
            assert await page.get_by_test_id('variation-result-card').count() == 0
            await page.get_by_test_id('variation-analyze-button').click()
            await page.get_by_test_id('variation-result-card').wait_for()
            assert 'Não criar' in await page.get_by_test_id('variation-summary').inner_text()
        await check('REAL read-only analyzer API: quantity, exhausted stock, blockers, stale-result clearing',analyzer)
        async def responsive():
            geometry=[]
            for width in [320,768,1024,1440]:
                await page.set_viewport_size({'width':width,'height':1024})
                for path,testid in [('/trimpro','trimpro-page'),('/variacoes','variation-analyzer-page')]:
                    await page.goto(BASE+path)
                    await page.get_by_test_id(testid).wait_for()
                    dimensions = await page.evaluate('''() => ({width:innerWidth,scroll:document.documentElement.scrollWidth,
                        main:document.querySelector('main').clientWidth, mainScroll:document.querySelector('main').scrollWidth})''')
                    geometry.append({'path':path,**dimensions})
                    assert dimensions['scroll'] <= width and dimensions['mainScroll'] <= dimensions['main']+1, geometry
            print('GEOMETRY',json.dumps(geometry))
        await check('Both screens no horizontal overflow at 320/768/1024/1440',responsive)
        async def navigation():
            await page.set_viewport_size({'width':390,'height':844})
            await page.goto(BASE+'/trimpro')
            await page.get_by_test_id('menu-toggle').click()
            await page.get_by_test_id('nav-variacoes').click()
            await page.get_by_test_id('variation-analyzer-page').wait_for()
            assert not await page.get_by_test_id('app-sidebar').is_visible()
            await page.get_by_test_id('variation-description-input').fill('TEST_Descrição')
            assert await page.get_by_test_id('variation-description-input').input_value() == 'TEST_Descrição'
        await check('Mobile navigation closes sidebar and form remains editable',navigation)
        error_text = await page.evaluate('''() => {
            const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]'));
            return errorElements.map(el => el.textContent).join(', ');
        }''')
        print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')
        print('PAGE_ERRORS',json.dumps(page_errors))
        (OUT/'review33_ui.json').write_text(json.dumps({'results':results,'page_errors':page_errors,'mocked':'TRIMPRO/robot/activity APIs; only analyzer uses real API'},indent=2))
        await browser.close()

if __name__ == '__main__':
    asyncio.run(main())