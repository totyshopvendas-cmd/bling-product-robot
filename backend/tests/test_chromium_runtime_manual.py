"""Isolated installation-race check + real empty browser; no supplier/Bling calls."""
import asyncio
import errno
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parents[1] / '.env')
import chromium_runtime as runtime


async def main():
    with tempfile.TemporaryDirectory() as folder:
        binary = Path(folder) / 'chromium_headless_shell-test/chrome-linux/headless_shell'
        binary.parent.mkdir(parents=True)
        binary.write_text('partial test binary')
        binary.chmod(0o755)
        assert not runtime.binary_ready(str(binary)), 'Partial extraction marked ready'
        completed = binary.parent.parent / 'INSTALLATION_COMPLETE'
        spawns = []

        class Installer:
            returncode = None

            async def communicate(self):
                await asyncio.sleep(0.15)
                completed.touch()
                self.returncode = 0
                return b'', b''

        async def spawn(*args, **kwargs):
            spawns.append(args)
            assert args[1:] == ('-m', 'playwright', 'install', 'chromium')
            assert runtime.installation_in_progress()
            return Installer()

        async def prepare():
            return await runtime.ensure_installed(lambda: str(binary), lambda: str(binary), AsyncMock())

        with patch.dict(os.environ, {'PLAYWRIGHT_BROWSERS_PATH': folder}), \
             patch.object(runtime.asyncio, 'create_subprocess_exec', side_effect=spawn):
            first = runtime.queue_installation(prepare)
            assert runtime.queue_installation(prepare) is first
            assert all(await asyncio.gather(first, prepare(), prepare()))
            assert len(spawns) == 1, 'Concurrent callers started duplicate installs'
            assert runtime.binary_ready(str(binary)) and not runtime.installation_in_progress()

    # The first launch reproduces ETXTBSY; second uses the REAL local Chromium.
    from playwright.async_api import async_playwright
    attempts = []
    async with async_playwright() as pw:
        async def launch(**options):
            attempts.append(options)
            if len(attempts) == 1:
                raise OSError(errno.ETXTBSY, 'Text file busy')
            return await pw.chromium.launch(**options)

        wrapped = SimpleNamespace(chromium=SimpleNamespace(launch=launch))
        browser = await runtime.launch_chromium(wrapped, headless=True, args=['--no-sandbox', '--disable-dev-shm-usage'])
        try:
            page = await browser.new_page()
            await page.set_content('<title>Chromium pronto</title>')
            assert await page.title() == 'Chromium pronto'
            assert len(attempts) == 2
        finally:
            await browser.close()
    report = {'passed': True, 'partial_binary_rejected': True, 'concurrent_installers': len(spawns),
              'etxtbsy_launch_attempts': len(attempts), 'real_empty_browser': True,
              'mocked': ['installer download in temporary directory', 'first ETXTBSY launch'],
              'supplier_requests': 0, 'bling_requests': 0, 'product_changes': 0}
    output = Path('/app/test_reports/chromium_runtime_manual.json')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    asyncio.run(main())