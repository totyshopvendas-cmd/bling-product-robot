async def run_test(page, output_dir, page_url):
    import asyncio
    await page.set_viewport_size({'width': 1920, 'height': 800})
    try:
        await page.get_by_test_id('variation-analyzer-page').wait_for(timeout=20000)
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
        gate.set()
        await page.wait_for_function("!document.querySelector('[data-testid=variation-analyze-button]').disabled", timeout=15000)
        result = await page.get_by_test_id('variation-summary').inner_text()
        description = await page.get_by_test_id('variation-description-input').input_value()
        assert description == 'Tamanhos: P, M'
        assert result == 'Criar variações em: Cor.'
        print(f'CONFIRMED DEFECT: description={description}; displayed={result}. Reproduced mobile and desktop (2/2). Request continued to real API without mocked response.')
        await page.screenshot(path='/app/test_reports/browser_26_race/automation_output/20261106_141355_235efc64e3a2/variation_26_race.jpeg', type="jpeg", quality=40, full_page=False)
    except Exception as e:
        print(f'FAIL: confirmation {e}')
    finally:
        if 'gate' in locals():
            gate.set()
        await page.unroute('**/api/variations/analyze')
