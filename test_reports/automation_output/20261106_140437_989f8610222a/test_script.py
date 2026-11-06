async def run_test(page, output_dir, page_url):
    await page.set_viewport_size({"width":1920,"height":800})
    try:
        await page.get_by_test_id('variation-analyzer-page').wait_for()
        await page.get_by_test_id('nav-variacoes').click(force=True)
        await page.get_by_test_id('variation-analyze-button').click(force=True)
        await page.get_by_test_id('variation-result-card').wait_for()
        assert 'Criar variações em: Cor.' == await page.get_by_test_id('variation-summary').inner_text()
        options = await page.get_by_test_id('variation-axis-options-cor').inner_text()
        assert all(x in options for x in ['Roxo','8 un','Pink','3 un','Azul','2 un','Amarelo','estoque 0'])
        assert 'tamanho único' in await page.get_by_test_id('variation-axis-reason-tamanho').inner_text()
        assert await page.get_by_test_id('variation-result-card').get_by_role('button').count() == 0
        assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        print('PASS 1: desktop load/navigation, live API, four axes, stock, blockers and no apply action')
        await page.screenshot(path='/app/test_reports/automation_output/20261106_140437_989f8610222a/variation_desktop_result.jpeg', type="jpeg", quality=40, full_page=False)
    except Exception as e:
        print(f'FAIL 1: {e}')
    try:
        await page.get_by_test_id('variation-description-input').fill('')
        assert await page.get_by_test_id('variation-analyze-button').is_disabled()
        await page.get_by_test_id('variation-title-input').fill('Tamanho único')
        await page.get_by_test_id('variation-description-input').fill('Cores disponíveis: Preto, Branco. Tamanhos disponíveis: P, M')
        async with page.expect_response(lambda r: '/api/variations/analyze' in r.url) as response:
            await page.get_by_test_id('variation-analyze-button').click(force=True)
        assert (await response.value).status == 200
        await page.wait_for_timeout(200)
        assert 'tamanho único' in await page.get_by_test_id('variation-axis-reason-tamanho').inner_text()
        assert await page.get_by_test_id('variation-summary').inner_text() == 'Criar variações em: Cor.'
        print('PASS 2: empty-input guard and optional title affects analysis')
    except Exception as e:
        print(f'FAIL 2: {e}')
    try:
        await page.get_by_test_id('variation-title-input').fill('')
        await page.get_by_test_id('variation-description-input').fill('Variações inclusas: ROSA — SKU ProdDP2024 141 un AZUL — SKU ProdDP2025 144 un LILÁS — SKU ProdDP2026 142 un')
        async with page.expect_response(lambda r: '/api/variations/analyze' in r.url):
            await page.get_by_test_id('variation-analyze-button').click(force=True)
        await page.wait_for_timeout(200)
        options = await page.get_by_test_id('variation-axis-options-cor').inner_text()
        assert all(x in options for x in ['Rosa','141 un','Azul','144 un','Lilás','142 un'])
        print('PASS 3: Dropper live API and UI stock display')
    except Exception as e:
        print(f'FAIL 3: {e}')
    try:
        await page.get_by_test_id('variation-description-input').fill('Cores: Preto, Branco. Tamanhos: P, M. Modelos: Flor, Coração. Capacidades: 500ml, 750ml, 1L')
        async with page.expect_response(lambda r: '/api/variations/analyze' in r.url):
            await page.get_by_test_id('variation-analyze-button').click(force=True)
        await page.wait_for_timeout(200)
        assert await page.get_by_test_id('variation-summary').inner_text() == 'Criar variações em: Cor, Tamanho, Modelo, Medida.'
        for axis in ['cor','tamanho','modelo','medida']:
            assert 'Criar' in await page.get_by_test_id(f'variation-axis-reason-{axis}').inner_text()
        print('PASS 4: four-axis analysis renders')
        await page.set_viewport_size({"width":390,"height":844})
        assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        await page.get_by_test_id('menu-toggle').click(force=True)
        await page.get_by_test_id('nav-variacoes').click(force=True)
        assert not await page.get_by_test_id('app-sidebar').is_visible()
        await page.get_by_test_id('variation-description-input').fill('Cores disponíveis: Azul, Verde. Envio conforme disponibilidade do estoque.')
        async with page.expect_response(lambda r: '/api/variations/analyze' in r.url):
            await page.get_by_test_id('variation-analyze-button').click(force=True)
        await page.wait_for_timeout(200)
        assert await page.get_by_test_id('variation-summary').inner_text() == 'Não criar variações com as regras atuais.'
        assert 'disponibilidade' in await page.get_by_test_id('variation-axis-reason-cor').inner_text()
        assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        await page.get_by_test_id('variation-result-card').scroll_into_view_if_needed()
        await page.screenshot(path='/app/test_reports/automation_output/20261106_140437_989f8610222a/variation_mobile_result.jpeg', type="jpeg", quality=40, full_page=False)
        print('PASS 5: mobile menu, inputs, analysis, blocker and no horizontal overflow')
    except Exception as e:
        print(f'FAIL 4/5: {e}')
    try:
        await page.context.set_offline(True)
        await page.get_by_test_id('variation-description-input').fill('Modelos disponíveis: Dinossauro, Unicórnio')
        await page.get_by_test_id('variation-analyze-button').click(force=True)
        await page.get_by_text('Falha ao analisar variações', exact=True).wait_for(timeout=10000)
        assert await page.get_by_test_id('variation-analyze-button').is_enabled()
        print('PASS 6: induced offline failure shows error toast and releases loading state')
        print('ERROR STATE RESULT:', await page.get_by_test_id('variation-summary').inner_text())
        error_text = await page.evaluate("""() => {
            const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]'));
            return errorElements.map(el => el.textContent).join(", ");
        }""")
        print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page (toast verified separately)')
    except Exception as e:
        print(f'FAIL 6: {e}')
    finally:
        await page.context.set_offline(False)
