"""Coordinate on-demand Chromium installation and launches; no supplier actions."""
import asyncio
import errno
import fcntl
import os
import signal
import sys
from contextlib import asynccontextmanager
from pathlib import Path

_install_task = None


def binary_ready(binary):
    if not binary:
        return False
    path = Path(binary)
    return path.is_file() and os.access(path, os.X_OK) and (path.parent.parent / 'INSTALLATION_COMPLETE').is_file()


def _lock_path():
    return Path(os.environ['PLAYWRIGHT_BROWSERS_PATH']) / '.totyshop-chromium.lock'


def installation_in_progress():
    path = _lock_path()
    if not path.exists():
        return False
    with path.open('r') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
    return False


@asynccontextmanager
async def installation_guard():
    path = _lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+') as handle:
        deadline = asyncio.get_running_loop().time() + 330
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if asyncio.get_running_loop().time() >= deadline:
                    raise RuntimeError('A preparação do Chromium ainda está em andamento; nenhuma captura foi iniciada.')
                await asyncio.sleep(0.25)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def queue_installation(ensure):
    global _install_task
    if _install_task is None or _install_task.done():
        _install_task = asyncio.create_task(ensure())
    return _install_task


async def ensure_installed(find_binary, expected_path, log):
    try:
        async with installation_guard():
            expected = expected_path()
            if binary_ready(expected or find_binary()):
                return True
            await log('warning', 'Preparando Chromium; a captura aguardará a instalação terminar.')
            proc = await asyncio.create_subprocess_exec(
                sys.executable, '-m', 'playwright', 'install', 'chromium', '--only-shell',
                env=dict(os.environ), stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, start_new_session=True,
            )
            try:
                await asyncio.wait_for(proc.communicate(), timeout=300)
            finally:
                if proc.returncode is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    await proc.communicate()
            if proc.returncode != 0 or not binary_ready(expected_path() or find_binary()):
                raise RuntimeError('Instalação do Chromium não foi concluída; captura não iniciada.')
            _cleanup_old_browsers(expected_path())
            await log('success', 'Chromium preparado; captura liberada.')
            return True
    except Exception as exc:
        await log('error', f'Falha ao preparar Chromium: {str(exc)[:180]}')
        return False


def _cleanup_old_browsers(keep_binary):
    """Remove other installed chromium/chromium_headless_shell revisions so the
    pod's ephemeral storage does not fill up with stale builds after a version
    pin change (this previously caused pod evictions)."""
    if not keep_binary:
        return
    import shutil
    base = Path(os.environ.get('PLAYWRIGHT_BROWSERS_PATH', '/pw-browsers'))
    keep_dir = Path(keep_binary).parent.parent.name
    try:
        for entry in base.iterdir():
            if not entry.is_dir():
                continue
            if entry.name == keep_dir:
                continue
            if entry.name.startswith('chromium-') or entry.name.startswith('chromium_headless_shell-'):
                shutil.rmtree(entry, ignore_errors=True)
    except Exception:
        pass


async def launch_chromium(playwright, **options):
    from johndrop_bot import _ensure_chromium_installed, _find_chromium_binary
    if not await _ensure_chromium_installed():
        raise RuntimeError('Chromium não está pronto; nenhuma captura foi iniciada.')
    # Protect the open/exec interval from our own installers. An external
    # bootstrap writer can still be active, so retry ONLY the ETXTBSY launch.
    async with installation_guard():
        for delay in (0, 0.5, 1, 2, 4, 8):
            if delay:
                await asyncio.sleep(delay)
            try:
                return await playwright.chromium.launch(**{**options, 'executable_path': _find_chromium_binary()})
            except Exception as exc:
                if 'ETXTBSY' not in str(exc) and getattr(exc, 'errno', None) != errno.ETXTBSY:
                    raise
                if delay == 8:
                    raise RuntimeError('Chromium ainda está ocupado pela preparação; nenhuma captura foi iniciada.') from exc