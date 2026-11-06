async def run_test(page, output_dir, page_url):
    import asyncio
    writes = []
    page.on('request', lambda r: writes.append((r.method, r.url)) if r.method in ['POST', 'PUT', 'PATCH', 'DELETE'] and '/api/' in r.url else None)
    inline = 'Cores: Preto, Branco. Tamanhos: P/M/G/GG. Modelos: Flor, Coração. Capacidades: 500ml/750ml/1L'
    for name, viewport in [('desktop', {'width':1920, 'height':1080}), ('mobile', {'width':390, 'height':844})]:
        await page.set_viewport_size(viewport)
        try:
            await page.get_by_test_id('variation-analyzer-page').wait_for(timeout=20000)
            await page.get_by_test_id('variation-title-input').fill('')
            await page.get_by_test_id('variation-description-input').fill(inline)
            await page.get_by_test_id('variation-analyze-button').click(force=True)
            await page.get_by_test_id('variation-summary').wait_for()
            assert await page.get_by_test_id('variation-summary').inner_text() == 'Criar variações em: Cor, Tamanho, Modelo, Medida.'
            for axis, options in {'cor':['preto','branco'], 'tamanho':['p','m','g','gg'], 'modelo':['flor','coração'], 'medida':['500ml','750ml','1l']}.items():
                assert 'Criar' in await page.get_by_test_id(f'variation-axis-reason-{axis}').inner_text()
                assert await page.get_by_test_id(f'variation-axis-options-{axis}').locator('[data-testid^="variation-option-stock-"]').count() == len(options)
                for option in options:
                    assert await page.get_by_test_id(f'variation-option-{axis}-{option}').is_visible()
            assert await page.locator('[data-sonner-toast]').count() == 0
            assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            assert await page.get_by_test_id('variation-result-card').get_by_role('button').count() == 0
            await page.get_by_test_id('variation-result-card').scroll_into_view_if_needed()
            await page.screenshot(path=f"/app/test_reports/browser_27_final/automation_output/20261106_141713_ad9f4d6279c7/variation_27_{name}.jpeg", type="jpeg", quality=40, full_page=False)
            print(f'PASS {name}: normal four-axis values, read-only result, no toast/overflow')
        except Exception as e:
            print(f'FAIL {name} normal: {e}')
        for field in ['description', 'title']:
            gate = asyncio.Event()
            started = asyncio.Event()
            async def delay_request(route):
                started.set()
                await gate.wait()
                await route.continue_()
            try:
                await page.route('**/api/variations/analyze', delay_request)
                await page.get_by_test_id('variation-title-input').fill('')
                await page.get_by_test_id('variation-description-input').fill('Cores: Azul, Verde')
                await page.get_by_test_id('variation-analyze-button').click(force=True)
                await asyncio.wait_for(started.wait(), timeout=10)
                assert await page.get_by_test_id('variation-analyze-button').is_disabled()
                await page.get_by_test_id(f'variation-{field}-input').fill('Tamanhos: P, M')
                assert await page.get_by_test_id('variation-result-card').count() == 0
                async with page.expect_response(lambda r: '/api/variations/analyze' in r.url, timeout=15000) as pending:
                    gate.set()
                response = await pending.value
                assert response.status == 200
                assert (await response.json())['summary'] == 'Criar variações em: Cor.'
                await page.wait_for_timeout(700)
                assert await page.get_by_test_id('variation-result-card').count() == 0
                assert await page.get_by_test_id('variation-error-alert').count() == 0
                assert await page.get_by_test_id('variation-analyze-button').is_enabled()
                print(f'PASS {name}: editing {field} discards old real response after HTTP 200')
            except Exception as e:
                print(f'FAIL {name} {field} race: {e}')
            finally:
                gate.set()
                await page.unroute('**/api/variations/analyze', delay_request)
        gate = asyncio.Event()
        started = asyncio.Event()
        count = [0]
        async def delay_first(route):
            count[0] += 1
            if count[0] == 1:
                started.set()
                await gate.wait()
            await route.continue_()
        try:
            await page.route('**/api/variations/analyze', delay_first)
            await page.get_by_test_id('variation-title-input').fill('')
            await page.get_by_test_id('variation-description-input').fill('Cores: Azul, Verde')
            await page.get_by_test_id('variation-analyze-button').click(force=True)
            await asyncio.wait_for(started.wait(), timeout=10)
            await page.get_by_test_id('variation-description-input').fill('Tamanhos: P, M')
            await page.get_by_test_id('variation-analyze-button').click(force=True)
            await page.get_by_test_id('variation-summary').wait_for()
            assert await page.get_by_test_id('variation-summary').inner_text() == 'Criar variações em: Tamanho.'
            async with page.expect_response(lambda r: '/api/variations/analyze' in r.url, timeout=15000) as pending:
                gate.set()
            assert (await pending.value).status == 200
            await page.wait_for_timeout(700)
            assert await page.get_by_test_id('variation-summary').inner_text() == 'Criar variações em: Tamanho.'
            assert await page.get_by_test_id('variation-analyze-button').is_enabled()
            print(f'PASS {name}: newer result preserved when older request finishes last')
        except Exception as e:
            print(f'FAIL {name} overlapping requests: {e}')
        finally:
            gate.set()
            await page.unroute('**/api/variations/analyze', delay_first)
    try:
        await page.get_by_test_id('menu-toggle').click(force=True)
        await page.get_by_test_id('nav-variacoes').wait_for(state='visible')
        await page.get_by_test_id('nav-variacoes').click(force=True)
        assert not await page.get_by_test_id('app-sidebar').is_visible()
        assert await page.locator('[data-sonner-toast]').count() == 0
        assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        print('PASS mobile: menu usable immediately after success, no toast or overflow')
    except Exception as e:
        print(f'FAIL mobile menu: {e}')
    try:
        assert writes and all(method == 'POST' and url.split('?')[0].endswith('/api/variations/analyze') for method, url in writes), writes
        print(f'PASS read-only network: {len(writes)} analyzer POSTs, zero product/robot writes')
        error_text = await page.evaluate("""() => {
            const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]'));
            return errorElements.map(el => el.textContent).join(', ');
        }""")
        print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')
    except Exception as e:
        print(f'FAIL read-only network/error check: {e}')
