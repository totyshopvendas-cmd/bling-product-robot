async def run_test(page, output_dir, page_url):
    import importlib.util
    spec=importlib.util.spec_from_file_location('ui29','/app/tests/ui_delivery29_focused.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    await module.run(page,audit=False)
    error_text=await page.evaluate("""() => {
    const errorElements = Array.from(document.querySelectorAll('.error, [class*="error"], [id*="error"]'));
    return errorElements.map(el => el.textContent).join(', ');
    }""")
    print(f'Found error message: {error_text}' if error_text else 'No error messages found on the page')
