async def run_test(page, output_dir, page_url):
    try:
        await page.set_viewport_size({"width":1920,"height":800})
        await page.get_by_test_id('variation-analyzer-page').wait_for()
        await page.get_by_test_id('variation-description-input').fill('Cores disponíveis: Preto, Branco. Tamanhos disponíveis: P, M. Modelos disponíveis: Flor, Coração. Capacidades disponíveis: 500ml, 750ml, 1L')
        async with page.expect_response(lambda r: '/api/variations/analyze' in r.url) as response:
            await page.get_by_test_id('variation-analyze-button').click(force=True)
        print('Four-axis payload response:', await (await response.value).json())
        await page.wait_for_timeout(200)
        assert await page.get_by_test_id('variation-summary').inner_text() == 'Criar variações em: Cor, Tamanho, Modelo, Medida.'
        for axis in ['cor','tamanho','modelo','medida']:
            assert 'Criar' in await page.get_by_test_id(f'variation-axis-reason-{axis}').inner_text()
        print('PASS 4: four axes render with explicit available labels')
    except Exception as e:
        print(f'FAIL 4: {e}')
    try:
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
        await page.get_by_test_id('variation-axis-cor').scroll_into_view_if_needed()
        await page.screenshot(path='/app/test_reports/automation_output/20261106_140518_da3836d8d685/variation_mobile_result.jpeg', type="jpeg", quality=40, full_page=False)
        print('PASS 5: mobile menu/input/results/blocker and no horizontal overflow')
    except Exception as e:
        print(f'FAIL 5: {e}')
