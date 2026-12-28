"""Shared, deterministic rules for manual and batch Bling enrichment."""
import html
import re


def plain(value):
    text = re.sub(r'<br\s*/?>|</(?:p|div|li)>', '\n', str(value or ''), flags=re.I)
    return html.unescape(re.sub(r'<[^>]+>', '', text)).strip()


def canonical(value):
    text = html.unescape(str(value or '')).replace('\r\n', '\n')
    text = re.sub(r'<br\s*/?>\s*', '\n', text, flags=re.I)
    return re.sub(r'\s+', ' ', text).strip()


def source_description(product):
    description = plain(product.get('descricaoCurta') or product.get('descricao'))
    extra = plain(product.get('descricaoComplementar'))
    if extra and canonical(extra) != canonical(description) and extra not in description:
        description = (description + '\n\n' + extra).strip()
    return description


def has_enriched_content(product):
    short = plain(product.get('descricaoCurta'))
    extra = plain(product.get('descricaoComplementar'))
    points = [re.sub(r'^[-•*]\s*', '', line).strip() for line in extra.splitlines() if re.match(r'^[-•*]\s+', line.strip())]
    return bool(len(short) >= 40 and canonical(short) != canonical(extra)
                and len(points) == 8 and len({p.casefold() for p in points if p}) == 8)


def authorization_needed(error):
    message = str(getattr(error, 'detail', error)).casefold()
    return 'reconect' in message or 'invalid_grant' in message or 'refresh token' in message and 'expir' in message


def error_result(error):
    reconnect = authorization_needed(error)
    return {'ok': False, 'reason': 'Reconecte o Bling em Configurações para continuar.' if reconnect else str(getattr(error, 'detail', error))[:240],
            'requires_reconnect': reconnect, 'code': 'BLING_RECONNECT_REQUIRED' if reconnect else 'ENRICHMENT_FAILED'}