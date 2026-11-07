async def run_test(page, output_dir, page_url):
    from pathlib import Path
    try:
        namespace={}
        exec(Path('/app/tests/ui_dropper_review30.py').read_text(),namespace)
        await namespace['run'](page)
    except Exception as exc:
        print('FAIL executing focused UI file:',repr(exc))
