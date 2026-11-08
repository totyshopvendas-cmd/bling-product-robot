"""Offline supplier-auth and stale-cache regression: no real login/Bling/DB writes."""
import asyncio
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parents[1] / '.env')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dropper_login as login
import dropper_source as source
import dropper_pipeline as pipeline
import dropper_bot as bot
from chromium_runtime import launch_chromium


class Collection:
    def __init__(self, docs=None):
        self.docs = docs or []

    async def update_one(self, query, update, **kwargs):
        row = next((d for d in self.docs if all(d.get(k) == v for k, v in query.items())), None)
        if row is None:
            row = dict(query)
            self.docs.append(row)
        row.update(copy.deepcopy(update['$set']))

    async def find_one(self, *args, **kwargs):
        return copy.deepcopy(max(self.docs, key=lambda d: d.get('started_at', ''))) if self.docs else None

    def find(self, *args, **kwargs):
        return self

    def sort(self, *args):
        return self

    def limit(self, *args):
        return self

    async def to_list(self, *args):
        return copy.deepcopy(self.docs)


async def auth_scenarios(browser):
    reports = []
    origin = 'https://dropper.example.test'
    for mode, expected in [('success', 'authenticated'), ('invalid', 'invalid_credentials'),
                           ('challenge', 'challenge_required'), ('false_dashboard', 'session_unconfirmed')]:
        context = await browser.new_context()
        page = await context.new_page()
        submissions = []

        async def route_handler(route):
            path = route.request.url.split(origin)[-1]
            if path == '/login':
                if mode == 'challenge':
                    html = '<body>Código de verificação<input autocomplete="one-time-code"></body>'
                else:
                    html = '''<form><input type="email"><input type="password"><button type="submit">Entrar</button></form>
                    <script>document.querySelector('form').onsubmit=async e=>{e.preventDefault();let r=await fetch('/api/auth/callback/credentials',{method:'POST'});let d=await r.json();if(r.ok)location.href=d.url;};</script>'''
                await route.fulfill(status=200, content_type='text/html', body=html)
            elif path == '/api/auth/callback/credentials':
                submissions.append(route.request.method)
                await route.fulfill(status=401 if mode == 'invalid' else 200, json={
                    'url': origin + ('/login?error=CredentialsSignin' if mode == 'invalid' else '/cliente/dashboard')})
            elif path == '/cliente/dashboard':
                await route.fulfill(status=200, content_type='text/html', body='<body><a href="/cliente/produtos">Produtos</a></body>')
            else:
                await route.abort()

        await page.route('**/*', route_handler)
        session = SimpleNamespace(status=200, json=AsyncMock(return_value={} if mode == 'false_dashboard' else {'user': {'name': 'Fixture'}}))
        with patch.object(page.context.request, 'get', AsyncMock(return_value=session)) as session_reads:
            try:
                result = await login.login_supplier(page, origin + '/login', 'fixture@example.test', 'fixture-only', timeout_ms=1500)
                actual = result['code']
            except login.DropperLoginError as exc:
                actual = exc.code
                assert 'fixture-only' not in str(exc)
        assert actual == expected, (mode, actual, expected)
        assert session_reads.await_count <= 3
        assert len(submissions) <= 1, 'Credentials resubmitted'
        reports.append({'case': mode, 'result': actual, 'submissions': len(submissions)})
        await context.close()
    return reports


async def source_scenarios():
    captures = Collection([{'id': 'old', 'status': 'completed', 'started_at': '2020', 'skus': ['PRODDP2404']}])
    old = {'sku': 'PRODDP2404', 'raw_title': 'Histórico preservado', 'source_refreshed': True}
    cached = Collection([copy.deepcopy(old)])
    runs = Collection()
    class Database:
        dropper_captures = captures
        dropper_runs = runs
        def __getitem__(self, name): return cached
    database = Database()
    save = AsyncMock()
    no_bling = AsyncMock(side_effect=AssertionError('Bling must not be queried after login/source failure'))
    with patch.object(source, 'db', database), patch.object(pipeline, 'db', database), \
         patch.object(bot, '_bling_product_exists', no_bling):
        try:
            await source.capture_and_save(1, AsyncMock(side_effect=login.DropperLoginError('invalid_credentials')), save)
            raise AssertionError('Failed login accepted')
        except login.DropperLoginError:
            pass
        save.assert_not_awaited()
        assert cached.docs == [old]
        assert (await source.latest_capture())['status'] == 'failed'
        try:
            await source.select_source_skus()
            raise AssertionError('Historical batch accepted automatically')
        except RuntimeError:
            pass
        bot.dropper_state.reset('import')
        with patch.object(pipeline, 'refresh_products', AsyncMock(side_effect=login.DropperLoginError('invalid_credentials'))):
            try:
                await pipeline.run_pipeline(1, dry_run=False, skus=['PRODDP2404'])
                raise AssertionError('Import did not stop after login failure')
            except RuntimeError:
                pass
        assert runs.docs[-1]['status'] == 'blocked' and runs.docs[-1]['items'] == []
        assert bot.dropper_state.processed == 0
        bot.dropper_state.reset('import')
        with patch.object(pipeline, 'refresh_products', AsyncMock(return_value=[])):
            try:
                await pipeline.run_pipeline(1, dry_run=False, skus=['PRODDP2404'])
                raise AssertionError('Empty refresh accepted')
            except RuntimeError:
                pass
        assert runs.docs[-1]['status'] == 'blocked' and bot.dropper_state.processed == 0
        bot.dropper_state.reset('import')
        with patch.object(pipeline, 'refresh_products', AsyncMock(return_value=[{'sku': 'PRODDP2404'}])):
            result = await pipeline.run_pipeline(1, dry_run=False, skus=['PRODDP2404'])
        assert not result['ok'] and result['items'][0]['action'] == 'error'
        no_bling.assert_not_awaited()
        assert cached.docs == [old]
        await source.capture_and_save(1, AsyncMock(return_value=[{'sku': 'PRODDP2500'}]), AsyncMock(return_value=1))
        assert await source.select_source_skus() == ['PRODDP2500']
    return {'old_products_preserved': True, 'failed_capture_blocks_default_import': True,
            'failed_login_aborts_before_processing_cache': True, 'unverified_source_blocks_bling': True,
            'default_import_selects_only_latest_capture': True, 'bling_requests': 0}


async def main():
    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        browser = await launch_chromium(pw, headless=True, args=['--no-sandbox', '--disable-dev-shm-usage'])
        try:
            auth = await auth_scenarios(browser)
        finally:
            await browser.close()
    source_report = await source_scenarios()
    report = {'passed': True, 'auth': auth, 'source': source_report,
              'mocked_apis': ['supplier form/session', 'MongoDB', 'Bling guard'], 'real_supplier_logins': 0}
    output = Path('/app/test_reports/dropper_login_source_manual.json')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    asyncio.run(main())