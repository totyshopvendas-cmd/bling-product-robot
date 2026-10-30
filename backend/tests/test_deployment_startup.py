"""Deployment regression: optional Playwright must never prevent server imports."""
import ast
import os
from pathlib import Path
import subprocess
import sys

from dotenv import load_dotenv
import requests

BACKEND = Path(__file__).resolve().parents[1]
load_dotenv(BACKEND.parent / "frontend" / ".env")
BASE_URL = os.environ["REACT_APP_BACKEND_URL"].rstrip("/")


def run_python(source):
    result = subprocess.run(
        [sys.executable, "-c", source], cwd=BACKEND,
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_playwright_declared_for_production():
    requirements = (BACKEND / "requirements.txt").read_text().splitlines()
    assert "playwright==1.60.0" in requirements


def test_affected_modules_compile():
    for name in ("stock_sync_bot.py", "category_mapping_bot.py", "server.py"):
        compile((BACKEND / name).read_text(), name, "exec")


def test_server_and_bot_modules_import():
    output = run_python(
        "import server, stock_sync_bot, category_mapping_bot; "
        "assert server.app.title == 'TotyShop Automation'; "
        "assert callable(stock_sync_bot.collect_supplier_items); "
        "assert callable(category_mapping_bot.scan_marketplace_trees); "
        "print('server_import_ok')"
    )
    assert "server_import_ok" in output


def test_startup_import_graph_has_no_eager_playwright():
    # Scan modules actually loaded by server; ignore function-local imports.
    output = run_python('''
import ast, pathlib, sys
import server
backend = pathlib.Path.cwd()
bad = []
def check(nodes, filename):
    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if isinstance(node, ast.ClassDef):
                check(node.body, filename)
            continue
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or '']
        else:
            names = []
        if any(name == 'playwright' or name.startswith('playwright.') for name in names):
            bad.append(f'{filename}:{node.lineno}')
        for _, value in ast.iter_fields(node):
            if isinstance(value, list):
                check([item for item in value if isinstance(item, ast.stmt)], filename)
for module in list(sys.modules.values()):
    filename = getattr(module, '__file__', None)
    if filename and pathlib.Path(filename).parent == backend and filename.endswith('.py'):
        check(ast.parse(pathlib.Path(filename).read_text()).body, filename)
assert not bad, bad
print('startup_graph_clean')
''')
    assert "startup_graph_clean" in output


def test_server_import_survives_missing_playwright():
    # Fault injection blocks the dependency; no API or database is mocked.
    output = run_python('''
import importlib.abc, sys
attempts = []
class MissingPlaywright(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'playwright' or fullname.startswith('playwright.'):
            attempts.append(fullname)
            raise ModuleNotFoundError("No module named 'playwright'", name=fullname)
sys.meta_path.insert(0, MissingPlaywright())
import server, stock_sync_bot, category_mapping_bot
assert server.app.title == 'TotyShop Automation'
assert attempts == [], attempts
print('missing_dependency_startup_ok')
''')
    assert "missing_dependency_startup_ok" in output


def test_category_functions_report_missing_dependency():
    output = run_python('''
import asyncio, importlib.abc, sys
class MissingPlaywright(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'playwright' or fullname.startswith('playwright.'):
            raise ModuleNotFoundError("No module named 'playwright'", name=fullname)
sys.meta_path.insert(0, MissingPlaywright())
import category_mapping_bot as bot
async def verify():
    for task in (bot.scan_marketplace_trees('TEST_unused', 'TEST_unused'),
                 bot.apply_mappings_for_categories('TEST_unused', 'TEST_unused', [1])):
        try:
            await task
        except RuntimeError as error:
            assert 'Playwright não está instalado' in str(error), str(error)
            assert isinstance(error.__cause__, ModuleNotFoundError)
        else:
            raise AssertionError('Missing dependency did not produce RuntimeError')
    assert await bot.apply_mappings_for_categories('TEST_unused', 'TEST_unused', []) == 0
asyncio.run(verify())
print('graceful_runtime_error_ok')
''')
    assert "graceful_runtime_error_ok" in output


def test_public_backend_root_is_reachable():
    response = requests.get(f"{BASE_URL}/api/", timeout=30)
    assert response.status_code == 200, response.text
    assert response.json() == {"app": "TotyShop Automation", "version": "0.1"}


def test_public_chromium_readiness():
    response = requests.get(f"{BASE_URL}/api/system/chromium-status", timeout=40)
    assert response.status_code == 200, response.text
    status = response.json()
    assert isinstance(status["installed"], bool)
    assert status["installed"] is True, status
    assert isinstance(status["path"], str) and status["path"], status
    print(f"Chromium readiness: {status}")