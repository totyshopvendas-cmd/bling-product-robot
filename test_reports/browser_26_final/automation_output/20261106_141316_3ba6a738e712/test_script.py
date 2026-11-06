async def run_test(page, output_dir, page_url):
    import asyncio
    requests_seen = []
    page.on('request', lambda r: requests_seen.append((r.method, r.url)))
    inline = 'Cores: Preto, Branco. Tamanhos: P/M/G/GG. Modelos: Flor, Coração. Capacidades: 500ml/750ml/1L'
    await page.set_viewport_size({'width': 1920, 'height': 800})
    try:
        await page.get_by_test_id('variation-analyzer-page').wait_for(timeout=20000)
        await page.get_by_test_id('nav-variacoes').click(force=True)
        await page.get_by_test_id('variation-analyze-button').click(force=True)
        await page.get_by_test_id('variation-summary').wait_for()
        assert await page.get_by_test_id('variation-summary').inner_text() == 'Criar variações em: Cor.'
        assert await page.get_by_test_id('variation-option-stock-cor-roxo').inner_text() == '8 un'
        assert await page.get_by_test_id('variation-option-stock-cor-amarelo').inner_text() == 'estoque 0'
        assert 'tamanho único' in await page.get_by_test_id('variation-axis-reason-tamanho').inner_text()
        assert await page.locator('[data-sonner-toast]').count() == 0
        print('PASS 1: live example, stock, blocker and no success toast')
    except Exception as e:
        print(f'FAIL 1: {e}')
    try:
        await page.get_by_test_id('variation-description-input').fill(inline)
        assert await page.get_by_test_id('variation-result-card').count() == 0
        await page.get_by_test_id('variation-analyze-button').click(force=True)
        await page.get_by_test_id('variation-summary').wait_for()
        assert await page.get_by_test_id('variation-summary').inner_text() == 'Criar variações em: Cor, Tamanho, Modelo, Medida.'
        for axis in ['cor', 'tamanho', 'modelo', 'medida']:
            assert 'Criar' in await page.get_by_test_id(f'variation-axis-reason-{axis}').inner_text()
        assert await page.get_by_test_id('variation-option-medida-1l').inner_text() == '1L'
        assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        assert await page.get_by_test_id('variation-result-card').get_by_role('button').count() == 0
        await page.get_by_test_id('variation-result-card').scroll_into_view_if_needed()
        await page.screenshot(path='/app/test_reports/browser_26_final/automation_output/20261106_141316_3ba6a738e712/variation_26_desktop.jpeg', type="jpeg", quality=40, full_page=False)
        await page.get_by_test_id('variation-title-input').fill('TEST_ title')
        assert await page.get_by_test_id('variation-result-card').count() == 0
        await page.get_by_test_id('variation-title-input').fill('')
        print('PASS 2: inline four axes, compact options, no overflow, title/description invalidate result')
    except Exception as e:
        print(f'FAIL 2: {e}')
    try:
        await page.set_viewport_size({'width': 390, 'height': 844})
        await page.get_by_test_id('variation-analyze-button').click(force=True)
        await page.get_by_test_id('variation-summary').wait_for()
        assert await page.get_by_test_id('variation-summary').inner_text() == 'Criar variações em: Cor, Tamanho, Modelo, Medida.'
        assert await page.locator('[data-sonner-toast]').count() == 0
        await page.get_by_test_id('menu-toggle').click(force=True)
        await page.get_by_test_id('nav-variacoes').wait_for(state='visible')
        await page.get_by_test_id('nav-variacoes').click(force=True)
        assert not await page.get_by_test_id('app-sidebar').is_visible()
        assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        await page.get_by_test_id('variation-result-card').scroll_into_view_if_needed()
        await page.screenshot(path='/app/test_reports/browser_26_final/automation_output/20261106_141316_3ba6a738e712/variation_26_mobile.jpeg', type="jpeg", quality=40, full_page=False)
        print('PASS 3: mobile four axes, immediate menu after success, no toast or overflow')
    except Exception as e:
        print(f'FAIL 3: {e}')
    try:
        await page.context.set_offline(True)
        await page.get_by_test_id('variation-analyze-button').click(force=True)
        await page.get_by_test_id('variation-error-alert').wait_for(timeout=10000)
        assert await page.get_by_test_id('variation-result-card').count() == 0
        assert await page.get_by_test_id('variation-analyze-button').is_enabled()
        await page.get_by_test_id('variation-description-input').fill('')
        assert await page.get_by_test_id('variation-error-alert').count() == 0
        assert await page.get_by_test_id('variation-analyze-button').is_disabled()
        print('PASS 4: failure clears prior result, edit clears error, empty input disabled')
        error_text = await page.evaluate("""() => {
            const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]'));
            return errorElements.map(el => el.textContent).join(', ');
        }""")
        print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')
    except Exception as e:
        print(f'FAIL 4: {e}')
    finally:
        await page.context.set_offline(False)
    try:
        await page.get_by_test_id('variation-description-input').fill('Variações inclusas: ROSA — SKU ProdDP2024 141 un AZUL — SKU ProdDP2025 144 un LILÁS — SKU ProdDP2026 142 un')
        await page.get_by_test_id('variation-analyze-button').click(force=True)
        await page.get_by_test_id('variation-summary').wait_for()
        assert await page.get_by_test_id('variation-option-stock-cor-rosa').inner_text() == '141 un'
        assert await page.get_by_test_id('variation-option-stock-cor-azul').inner_text() == '144 un'
        assert await page.get_by_test_id('variation-option-stock-cor-lilás').inner_text() == '142 un'
        print('PASS 5: live Dropper stock rendering and network recovery')
    except Exception as e:
        print(f'FAIL 5: {e}')
    try:
        gate = asyncio.Event()
        started = asyncio.Event()
        async def delay_request(route):
            started.set()
            await gate.wait()
            await route.continue_()
        await page.route('**/api/variations/analyze', delay_request)
        await page.get_by_test_id('variation-description-input').fill('Cores: Azul, Verde')
        await page.get_by_test_id('variation-analyze-button').click(force=True)
        await asyncio.wait_for(started.wait(), timeout=10)
        await page.get_by_test_id('variation-description-input').fill('Tamanhos: P, M')
        assert await page.get_by_test_id('variation-result-card').count() == 0
        gate.set()
        await page.get_by_test_id('variation-analyze-button').wait_for(state='visible')
        await page.wait_for_function("!document.querySelector('[data-testid=variation-analyze-button]').disabled", timeout=15000)
        if await page.get_by_test_id('variation-result-card').count():
            print('FAIL 6: stale in-flight result returns after edit; current=Tamanhos: P, M; result=' + await page.get_by_test_id('variation-summary').inner_text())
        else:
            print('PASS 6: editing during an in-flight request invalidates its response')
    except Exception as e:
        print(f'FAIL 6: {e}')
    finally:
        if 'gate' in locals():
            gate.set()
        await page.unroute('**/api/variations/analyze')
    try:
        writes = [(method, url) for method, url in requests_seen if method in ['POST', 'PUT', 'PATCH', 'DELETE'] and '/api/' in url]
        assert writes and all(method == 'POST' and '/api/variations/analyze' in url for method, url in writes), writes
        print('PASS 7: only analyzer POSTs; no product/robot write endpoints; ' + str(writes))
    except Exception as e:
        print(f'FAIL 7: {e}')
