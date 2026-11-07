"""One offline manual reproduction of PRODDP2023. Bling/Mongo fully MOCKED."""
import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / '.env')

import dropper_bot as bot
import dropper_pipeline as pipeline
import dropper_stock as stock


async def scenario():
    parent = {'id': 1, 'codigo': 'PRODDP2023', 'nome': 'Lancheira', 'formato': 'V', 'variacoes': [
        {'id': pid, 'codigo': 'PRODDP2023-COR-' + code, 'variacao': {'nome': 'Cor:' + name}}
        for pid, code, name in [(2, 'ROSA', 'Rosa'), (3, 'AZUL', 'Azul'), (4, 'LILAS', 'Lilás')]]}
    product = {'sku': 'PRODDP2023', 'dropper_id': '2023', '_run_id': 'OFFLINE_ONLY',
               'raw_description': 'ESTOQUE 426\nVariações inclusas:\nROSA — SKU ProdDP2024 141 un\nAZUL — SKU ProdDP2025 143 un\nLilás — SKU ProdDP2026 142 un\nDESCRIÇÃO\nLancheira.'}
    balances, delayed, posts, reads, checkpoints = {2: 141, 3: 0, 4: 0}, {}, [], [], []

    async def request(method, path, **kwargs):
        if method == 'GET' and path == '/depositos':
            data = [{'id': 99, 'padrao': True}]
        elif method == 'GET' and path == '/estoques/saldos/99':
            pid = kwargs['params']['idsProdutos[]'][0]
            reads.append(pid)
            qty = balances[pid]
            if delayed.get(pid):
                delayed[pid] -= 1
                qty = 0  # Simulate old saldo immediately after accepted POST.
            data = [{'produto': {'id': pid}, 'saldoFisicoTotal': qty}]
        elif method == 'POST' and path == '/estoques':
            body = kwargs['json']
            assert kwargs['retry_mutations'] is False and body['operacao'] == 'B'
            pid = body['produto']['id']
            posts.append(pid)
            assert posts.count(pid) == 1, 'Mutation was replayed'
            if pid == 3:
                return httpx.Response(429, json={'error': {'message': 'MOCKED rate limit'}})
            assert pid == 4, 'Rosa already correct; do not write it again'
            balances[pid] = body['quantidade']
            delayed[pid] = 1
            data = {}
        else:
            raise AssertionError(f'External/non-stock request forbidden: {method} {path}')
        return httpx.Response(200, json={'data': data})

    async def full(pid):
        if pid == 1:
            return copy.deepcopy(parent)
        return copy.deepcopy(next(c for c in parent['variacoes'] if c['id'] == pid))

    async def persist(query, update, **kwargs):
        checkpoints.append(copy.deepcopy(update))

    database = SimpleNamespace(dropper_before_changes=SimpleNamespace(insert_one=AsyncMock()),
                               dropper_runs=SimpleNamespace(update_one=AsyncMock(side_effect=persist)))
    prep = {'payload': {}, 'issues': [], 'stock': 426, 'photos': 0, 'content_mode': 'source',
            'variation_plan': {'status': 'preserved', 'entries': []}}
    with patch.object(stock.bling_service, 'bling_request', AsyncMock(side_effect=request)), \
         patch.object(pipeline, 'db', database), \
         patch.object(pipeline, 'full_product', AsyncMock(side_effect=full)), \
         patch.object(pipeline, '_patch', AsyncMock(return_value=[])), \
         patch.object(bot, 'ensure_dropper_supplier', AsyncMock(return_value={'id': 88})), \
         patch.object(bot, '_link_dropper_supplier', AsyncMock(return_value='updated')):
        result = await pipeline.apply_product(product, copy.deepcopy(parent), prep)

    assert posts == [3, 4], 'Azul failure prevented Lilás, or a POST was replayed'
    assert balances == {2: 141, 3: 0, 4: 142}
    assert result['action'] == 'partial' and result['variation_plan']['stock_confirmed'] is False
    assert len(result['stocks']) == 2 and all(r['verified'] for r in result['stocks'])
    assert len(result['stock_errors']) == 1 and result['stock_errors'][0]['sku'] == 'PRODDP2023-COR-AZUL'
    assert result['stock_errors'][0]['after'] is None and result['stock_errors'][0]['quantity'] == 143
    assert 'HTTP 429' in result['stock_errors'][0]['error']
    progress = checkpoints[-1]['$set']['current_progress']
    assert progress['stage'] == 'finished' and len(progress['stocks']) == 2 and len(progress['stock_errors']) == 1
    assert any('PRODDP2023-COR-AZUL' in issue for issue in result['issues'])
    report = {'passed': True, 'sku': 'PRODDP2023', 'mocked_apis': ['Bling', 'MongoDB'], 'external_writes': 0,
              'scenario': 'Rosa already correct; Azul POST429; Lilás accepted with delayed read-back',
              'simulated_post_ids': posts, 'simulated_balances': balances, 'action': result['action'],
              'verified_stocks': result['stocks'], 'pending_stocks': result['stock_errors'],
              'stock_confirmed': result['variation_plan']['stock_confirmed'], 'checkpoint_verified': True}
    output = Path('/app/test_reports/dropper_stock_partial_manual.json')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    asyncio.run(scenario())