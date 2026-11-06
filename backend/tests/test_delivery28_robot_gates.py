"""Worker/manual/bulk variation opt-in and detector edge regressions; IO MOCKED."""
import ast
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from .test_delivery28_isolated import Collection
import bling_enrichment as be
import enrich_worker as worker
import johndrop_bot as john
import bulk_enrichment as bulk
import robot_variations as rv
from variation_detector import analyze_variations

def test_worker_and_john_opt_in_mocked(monkeypatch):
    collection=Collection([{'sku':'TEST_WORKER','status':'pending','raw_title':'TEST','raw_description':'Cores: Azul, Verde'}])
    monkeypatch.setattr(worker,'db',SimpleNamespace(enrich_pending=collection))
    monkeypatch.setattr(worker,'_find_in_bling',AsyncMock(return_value={'id':1}))
    monkeypatch.setattr(worker,'_is_ready_for_enrichment',AsyncMock(return_value=(True,'TEST images')))
    monkeypatch.setattr(worker,'add_log',AsyncMock())
    enrich=AsyncMock(return_value={'ok':True,'product_id':1})
    monkeypatch.setattr(be,'enrich_product_by_sku',enrich)
    asyncio.run(worker._tick())
    assert enrich.call_args.kwargs['allow_variations'] is True
    assert collection.docs[0]['status']=='done'
    asyncio.run(john._safe_enrich_bling('TEST_JOHN','TEST','Cores: Azul, Verde'))
    assert enrich.call_args.kwargs['allow_variations'] is True

def test_manual_opt_in_source_without_server_start():
    tree=ast.parse(Path('/app/backend/server.py').read_text())
    handler=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='bling_enrich_endpoint')
    call=next(n for n in ast.walk(handler) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)
              and n.func.attr=='enrich_product_by_sku')
    assert any(k.arg=='allow_variations' and k.value.value is True for k in call.keywords)

def test_bulk_never_opts_in(monkeypatch):
    full={'id':1,'codigo':'TEST_BULK','nome':'TEST','descricao':'Cores: Azul, Verde'}
    monkeypatch.setattr(bulk,'_fetch_full',AsyncMock(return_value=full))
    monkeypatch.setattr(bulk,'_has_content',lambda full:False)
    enrich=AsyncMock(return_value={'ok':True}); monkeypatch.setattr(be,'enrich_product_by_sku',enrich)
    asyncio.run(bulk._enrich_one(1))
    assert enrich.call_args.kwargs.get('allow_variations',False) is False

def test_complete_existing_analyzes_without_creating(monkeypatch):
    raw=Collection([{'sku':'TEST_EXISTING','raw_title':'TEST','raw_description':'Cores: Azul, Verde'}])
    monkeypatch.setattr(be,'db',SimpleNamespace(product_raw=raw))
    monkeypatch.setattr(rv,'db',SimpleNamespace(robot_variation_decisions=Collection()))
    monkeypatch.setattr(rv,'add_log',AsyncMock())
    guard=AsyncMock(side_effect=AssertionError('Real Bling IO forbidden'))
    monkeypatch.setattr(be.bling_service,'bling_request',guard)
    monkeypatch.setattr(be,'update_bling_product',AsyncMock(return_value=True))
    monkeypatch.setattr(be,'apply_supplier_and_stores',AsyncMock(return_value={}))
    monkeypatch.setattr(be,'_upsert_enriched_cache',AsyncMock())
    monkeypatch.setattr(be,'_save_log',AsyncMock())
    result=asyncio.run(be.complete_existing_product(1,'TEST_EXISTING',{'id':1,'codigo':'TEST_EXISTING','nome':'TEST'}))
    assert result['variation_plan']['status']=='preview' and result['variations_created']==0
    assert guard.await_count==0

@pytest.mark.parametrize('description,title,axis,expected',[
    ('<p>Cores: Azul (esgotado)</p><p>Verde (3 un)</p>','', 'Cor',['Azul','Verde']),
    ('Cor única: Preto. Tamanhos: P, M','', 'Tamanho',['P','M']),
    ('Tamanhos: P, M','Produto Tamanho único', 'Tamanho',['P','M']),
    ('Capacidades: 1,5 L, 2,5 L','', 'Medida',['1,5 L','2,5 L']),
])
def test_html_scoped_title_and_decimal_measures(description,title,axis,expected):
    result=analyze_variations(description,title)
    chosen=next(a for a in result.axes if a.axis==axis)
    assert [o.value for o in chosen.options]==expected
    if title: assert chosen.blocked and not chosen.should_create
    else: assert chosen.should_create