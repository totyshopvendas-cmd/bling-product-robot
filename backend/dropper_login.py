"""Supplier login only: one submission, positive session proof, safe diagnostics."""
import re
import time
from urllib.parse import parse_qs, urljoin, urlsplit


MESSAGES = {
    'invalid_credentials': 'O Dropper recusou o usuário ou a senha. Nenhum produto foi capturado.',
    'challenge_required': 'O Dropper solicitou verificação humana ou código de acesso. A captura foi interrompida.',
    'rate_limited': 'O Dropper limitou as tentativas de acesso. Aguarde antes de tentar novamente.',
    'provider_unavailable': 'O portal Dropper está indisponível no momento. Nenhum dado antigo será usado.',
    'form_not_ready': 'O formulário Dropper não ficou pronto. Nenhuma senha foi reenviada.',
    'submission_unconfirmed': 'O formulário não confirmou o envio. Nenhuma nova tentativa automática foi feita.',
    'session_unconfirmed': 'O Dropper não confirmou a sessão após o envio. Nenhum dado antigo será usado.',
    'unexpected_origin': 'O Dropper redirecionou para um endereço não reconhecido. A captura foi interrompida.',
}


class DropperLoginError(RuntimeError):
    def __init__(self, code, status=None):
        self.code, self.http_status = code, status
        super().__init__(MESSAGES[code])


async def login_supplier(page, login_url, username, password, timeout_ms=60000):
    from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError, expect
    host = urlsplit(login_url).hostname
    allowed_hosts = {host, 'app.' + host.split('.', 1)[1]}
    evidence = {'submitted': False, 'response_seen': False, 'status': None, 'error': None}
    session_checks = 0

    async def response_seen(response):
        url = urlsplit(response.url)
        if url.hostname not in allowed_hosts or not url.path.endswith('/api/auth/callback/credentials'):
            return
        evidence.update(response_seen=True, status=response.status)
        if response.status == 429:
            evidence['error'] = 'rate_limited'
        elif response.status >= 500:
            evidence['error'] = 'provider_unavailable'
        elif response.status == 401:
            evidence['error'] = 'invalid_credentials'
        try:
            data = await response.json()
            error = data.get('error') if isinstance(data, dict) else None
            if isinstance(data, dict) and isinstance(data.get('url'), str):
                error = error or parse_qs(urlsplit(data['url']).query).get('error', [None])[0]
            if error == 'CredentialsSignin':
                evidence['error'] = 'invalid_credentials'
        except Exception:
            pass  # Never retain response bodies, credentials, tokens or cookies.

    async def visible_failure():
        body = (await page.locator('body').inner_text(timeout=3000)).lower()
        challenge = page.locator('input[autocomplete="one-time-code"]:visible, iframe[title*="challenge"]:visible')
        if await challenge.count() or re.search(r'verifique que voc[eê] [eé] humano|c[oó]digo de verifica[çc][aã]o|autentica[çc][aã]o de dois fatores', body):
            raise DropperLoginError('challenge_required')
        if re.search(r'credenciais inv[aá]lidas|(?:senha|usu[aá]rio|e-?mail).{0,30}(?:incorret[oa]s?|inv[aá]lid[oa]s?)', body):
            raise DropperLoginError('invalid_credentials', evidence['status'])

    async def authenticated():
        nonlocal session_checks
        parsed = urlsplit(page.url)
        if parsed.hostname not in allowed_hosts:
            raise DropperLoginError('unexpected_origin')
        if 'login' in parsed.path.lower() or await page.locator('input[type="password"]:visible').count():
            return False
        marker = page.locator('a[href*="/cliente/produtos"]:visible, a[href*="logout"]:visible, a[href*="signout"]:visible')
        if not await marker.count():
            return False
        session_checks += 1
        response = await page.context.request.get(urljoin(page.url, '/api/auth/session'), timeout=10000)
        if response.status == 429:
            raise DropperLoginError('rate_limited', 429)
        if response.status >= 500:
            raise DropperLoginError('provider_unavailable', response.status)
        data = await response.json() if response.status == 200 else {}
        confirmed = bool(isinstance(data, dict) and data.get('user'))
        if not confirmed and session_checks >= 3:
            raise DropperLoginError('session_unconfirmed', response.status)
        return confirmed

    page.on('response', response_seen)
    try:
        response = await page.goto(login_url, wait_until='domcontentloaded', timeout=timeout_ms)
        if response and response.status == 429:
            raise DropperLoginError('rate_limited', 429)
        if response and response.status >= 500:
            raise DropperLoginError('provider_unavailable', response.status)
        # Network-idle is not required: portal analytics/polling must not prevent login.
        try:
            await page.wait_for_load_state('load', timeout=min(15000, timeout_ms))
        except PlaywrightTimeoutError:
            pass
        await visible_failure()
        if await authenticated():
            return {'ok': True, 'code': 'authenticated', 'session_confirmed': True}
        email = page.locator('input[type="email"]:visible').first
        secret = page.locator('input[type="password"]:visible').first
        submit = page.locator('button[type="submit"]:visible, button:has-text("Entrar"):visible').first
        await email.wait_for(state='visible', timeout=min(30000, timeout_ms))
        await secret.wait_for(state='visible', timeout=min(30000, timeout_ms))
        await email.fill(username)
        await secret.fill(password)
        await expect(email).to_have_value(username, timeout=5000)
        await expect(secret).to_have_value(password, timeout=5000)
        await expect(submit).to_be_enabled(timeout=min(15000, timeout_ms))
        evidence['submitted'] = True
        await submit.click()
        deadline = time.monotonic() + timeout_ms / 1000
        while time.monotonic() < deadline:
            if evidence['error']:
                raise DropperLoginError(evidence['error'], evidence['status'])
            try:
                await visible_failure()
                if await authenticated():
                    return {'ok': True, 'code': 'authenticated', 'session_confirmed': True}
            except PlaywrightError:
                pass  # A redirect may temporarily replace the document.
            await page.wait_for_timeout(250)
        raise DropperLoginError('session_unconfirmed' if evidence['response_seen'] else 'submission_unconfirmed', evidence['status'])
    except DropperLoginError:
        raise
    except Exception:
        # Playwright errors may include fill() values: never expose their text.
        raise DropperLoginError('session_unconfirmed' if evidence['submitted'] else 'form_not_ready') from None
    finally:
        page.remove_listener('response', response_seen)