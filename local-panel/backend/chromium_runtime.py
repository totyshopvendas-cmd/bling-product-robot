"""Coordinate on-demand Chromium installation and launches; no supplier actions.

Funciona em Linux (containers) e Windows (PC local): o lock de instalação usa
fcntl no Linux/macOS e msvcrt no Windows.
"""
import asyncio
import errno
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

try:  # POSIX
    import fcntl  # type: ignore
except ImportError:  # Windows
    fcntl = None

try:  # Windows
    import msvcrt  # type: ignore
except ImportError:
    msvcrt = None

_install_task = None


def browsers_path() -> str:
    value = (os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if value:
        return value
    return str(Path(__file__).resolve().parent.parent / "tools" / "ms-playwright")


def binary_ready(binary):
    if not binary:
        return False
    path = Path(binary)
    if not path.is_file():
        return False
    if (path.parent.parent / "INSTALLATION_COMPLETE").is_file():
        return True
    # Navegadores já instalados no Windows (Edge/Chrome) não têm o marcador
    # do Playwright, mas funcionam normalmente com executable_path.
    return "ms-playwright" not in str(path).replace("\\", "/").lower()


def _lock_path():
    return Path(browsers_path()) / ".totyshop-chromium.lock"


def _try_lock(handle) -> bool:
    """Tenta obter um lock exclusivo não-bloqueante no arquivo aberto."""
    if fcntl is not None:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except (BlockingIOError, OSError):
            return False
    if msvcrt is not None:
        try:
            handle.seek(0)
            if not handle.read(1):
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    return True


def _unlock(handle) -> None:
    if fcntl is not None:
        try:
            fcntl.flock(handle, fcntl.LOCK_UN)
        except OSError:
            pass
    elif msvcrt is not None:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


def installation_in_progress():
    path = _lock_path()
    if not path.exists():
        return False
    try:
        with path.open("r+b") as handle:
            if _try_lock(handle):
                _unlock(handle)
                return False
            return True
    except Exception:
        return False


@asynccontextmanager
async def installation_guard():
    path = _lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        deadline = asyncio.get_running_loop().time() + 330
        while True:
            if _try_lock(handle):
                break
            if asyncio.get_running_loop().time() >= deadline:
                raise RuntimeError("A preparação do Chromium ainda está em andamento; nenhuma captura foi iniciada.")
            await asyncio.sleep(0.25)
        try:
            yield
        finally:
            _unlock(handle)


def queue_installation(ensure):
    global _install_task
    if _install_task is None or _install_task.done():
        _install_task = asyncio.create_task(ensure())
    return _install_task


async def ensure_installed(find_binary, expected_path, log):
    try:
        async with installation_guard():
            expected = expected_path()
            if binary_ready(find_binary() or expected):
                return True
            await log("warning", "Preparando Chromium; a captura aguardará a instalação terminar.")
            env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": browsers_path()}
            kwargs = {}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(asyncio.subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                kwargs["start_new_session"] = True
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "playwright", "install", "chromium",
                env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                **kwargs,
            )
            try:
                await asyncio.wait_for(proc.communicate(), timeout=600)
            finally:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    try:
                        await proc.communicate()
                    except Exception:
                        pass
            if proc.returncode != 0 or not binary_ready(find_binary() or expected_path()):
                raise RuntimeError("Instalação do Chromium não foi concluída; captura não iniciada.")
            _cleanup_old_browsers(expected_path())
            await log("success", "Chromium preparado; captura liberada.")
            return True
    except Exception as exc:
        await log("error", f"Falha ao preparar Chromium: {str(exc)[:180]}")
        return False


def _cleanup_old_browsers(keep_binary):
    if not keep_binary:
        return
    import shutil
    base = Path(browsers_path())
    keep_dir = Path(keep_binary).parent.parent.name
    try:
        for entry in base.iterdir():
            if not entry.is_dir() or entry.name == keep_dir:
                continue
            if entry.name.startswith("chromium-") or entry.name.startswith("chromium_headless_shell-"):
                shutil.rmtree(entry, ignore_errors=True)
    except Exception:
        pass


def _is_browser_busy_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return (
        "etxtbsy" in text
        or getattr(exc, "errno", None) == errno.ETXTBSY
        or "winerror 32" in text
        or "being used by another process" in text
        or "access is denied" in text
        or "os error 5" in text
    )


async def launch_chromium(playwright, **options):
    from johndrop_bot import _ensure_chromium_installed, _find_chromium_binary
    if not await _ensure_chromium_installed():
        raise RuntimeError("Chromium não está pronto; nenhuma captura foi iniciada.")
    async with installation_guard():
        binary = _find_chromium_binary()
        if not binary:
            raise RuntimeError("Navegador não encontrado (Edge/Chrome/Chromium); instale ou rode o INICIAR_TOTYSHOP.bat novamente.")
        low = binary.replace("\\", "/").lower()
        if low.endswith("msedge.exe"):
            # channel é o modo recomendado pelo Playwright para Edge no Windows
            launch_options = {k: v for k, v in options.items() if k != "executable_path"}
            launch_options["channel"] = "msedge"
        elif low.endswith("chrome.exe"):
            launch_options = {k: v for k, v in options.items() if k != "executable_path"}
            launch_options["channel"] = "chrome"
        else:
            launch_options = {**options, "executable_path": binary}
        launch_options.setdefault("timeout", 30000)
        for delay in (0, 0.5, 1, 2, 4, 8):
            if delay:
                await asyncio.sleep(delay)
            try:
                return await playwright.chromium.launch(**launch_options)
            except Exception as exc:
                if not _is_browser_busy_error(exc):
                    raise
                if delay == 8:
                    raise RuntimeError("Chromium ainda está ocupado pela preparação; nenhuma captura foi iniciada.") from exc
