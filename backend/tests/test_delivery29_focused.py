"""Iteration29 fixed paths: ALL Bling, Mongo, LLM, supplier and tracker IO MOCKED."""
import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openpyxl import load_workbook
from .test_delivery28_isolated import Collection, response, job, run
import bling_variations as bv
import robot_variations as rv
import bling_enrichment as be
import enrich_worker as worker
import dropper_bot as dp
import export_audit as ea
import product_exports as pe
import magalu_export as me
from variation_detector import analyze_variations


@pytest.fixture(autouse=True)
def safe(monkeypatch):
    db = SimpleNamespace(product_raw=Collection(), robot_variation_decisions=Collection(),
                         product_export_jobs=Collection(), product_export_snapshots=Collection(),
                         enrich_pending=Collection())
    for mod in (bv, rv, be, worker, dp, ea, pe, me):
        if hasattr(mod, 'db'): monkeypatch.setattr(mod, 'db', db)
        if hasattr(mod, 'add_log'): monkeypatch.setattr(mod, 'add_log', AsyncMock())
    monkeypatch.setattr(bv.bling_service, 'bling_request', AsyncMock(side_effect=AssertionError('Unmocked Bling IO')))
    monkeypatch.setattr(me, '_ai_enhance', AsyncMock(side_effect=AssertionError('AI forbidden')))
    monkeypatch.setattr(pe, '_launch', lambda _: None)
    import enrichment_tracker
    monkeypatch.setattr(enrichment_tracker, 'track', lambda *a, **k: None)
    return db


@pytest.mark.parametrize('code,warehouse,ok', [(200,99,True),(503,99,False),(200,None,False)])
def test_stock_helper_explicit_contract(monkeypatch, code, warehouse, ok):
    monkeypatch.setattr(bv, '_get_default_deposito_id', AsyncMock(return_value=warehouse))
    request = AsyncMock(return_value=response(code, {}))
    monkeypatch.setattr(bv.bling_service, 'bling_request', request)
    result = run(bv._set_children_stock([2,3], 0))
    assert result == {'ok':ok, 'failed_ids':[] if ok else [2,3]}
    assert request.await_count == (2 if warehouse else 0)
    for call in request.call_args_list:
        assert call.args == ('POST','/estoques') and call.kwargs['json']['quantidade'] == 0


def patch_response(method, path, **kwargs):
    if method == 'PATCH':
        return response(data={'variations':{'saved':[{'id':2,'nomeVariacao':'Cor:Azul'}, {'id':3,'nomeVariacao':'Cor:Verde'}]}})
    if method == 'GET': return response(data={'id':1,'codigo':'TEST_PARENT','nome':'TEST'})
    return response(503)


@pytest.mark.parametrize('warehouse',[99,None])
def test_created_partial_stock_fail_is_review(safe, monkeypatch, warehouse):
    monkeypatch.setattr(bv, '_get_default_deposito_id', AsyncMock(return_value=warehouse))
    monkeypatch.setattr(bv.bling_service, 'bling_request', AsyncMock(side_effect=patch_response))
    parent = {'id':1,'codigo':'TEST_PARENT','nome':'TEST'}
    result = run(bv.create_variations(1,parent,['Azul','Verde'],total_stock=5))
    assert result['created']==2 and result['stock_ok'] is False and result['stock_errors']
    plan = run(rv.apply_variation_plan(1,parent,'Cores: Azul (2 un), Verde (3 un)', '', 'TEST_PARENT', total_stock=5,allow_create=True))
    assert plan['status']=='review' and plan['created']==2 and plan['stock_confirmed'] is False
    assert 'Revisão' in plan['reason'] and 'sem nova tentativa automática' in plan['reason']
    assert plan['stock_errors'] and safe.robot_variation_decisions.docs[0]['plan']==plan
    assert rv.add_log.call_args.args[0]=='warning'


@pytest.mark.parametrize('status',['review','error'])
def test_enrichment_partial_log_and_failure_propagation(safe, monkeypatch, status):
    parent={'id':1,'codigo':'TEST_ENRICH','nome':'TEST','estoque':{'saldoVirtualTotal':5}}
    for name, value in [('find_bling_product_by_sku',parent),('_wait_for_johndrop_sync',parent),
                        ('generate_short_description','TEST descrição'),('generate_bullet_points',['TEST bullet']),
                        ('pick_or_create_category',None),('update_bling_product',True),
                        ('_upsert_enriched_cache',None),('apply_supplier_and_stores',{})]:
        monkeypatch.setattr(be,name,AsyncMock(return_value=value))
    plan={'status':status,'created':2,'applied':True,'stock_confirmed':False,
          'stock_errors':['TEST saldo não confirmado'],'reason':'TEST revisão necessária'}
    async def ensure(*args,**kwargs):
        kwargs['decision'].update(copy.deepcopy(plan)); return ['Azul','Verde'],2
    monkeypatch.setattr(be,'_ensure_variations_from_raw',AsyncMock(side_effect=ensure))
    log=AsyncMock(); monkeypatch.setattr(be,'_save_log',log)
    result=run(be.enrich_product_by_sku('TEST_ENRICH','TEST','Cores: Azul, Verde',allow_variations=True))
    assert result['ok'] is False and result['needs_review'] is True and result['variation_plan']==plan
    assert result['variations_created']==2 and log.call_args.args[1]=='partial'
    assert log.call_args.kwargs['variation_plan']==plan


def test_worker_needs_review_does_not_retry(safe,monkeypatch):
    safe.enrich_pending.docs=[{'sku':'TEST_WORKER','status':'pending','raw_title':'TEST','queued_at':'TEST'}]
    monkeypatch.setattr(worker,'_find_in_bling',AsyncMock(return_value={'id':1}))
    monkeypatch.setattr(worker,'_is_ready_for_enrichment',AsyncMock(return_value=(True,'TEST ready')))
    # Final giveup sweep irrelevant here; replace simulator's unsupported $gte.
    monkeypatch.setattr(safe.enrich_pending,'update_many',AsyncMock())
    plan={'status':'review','created':2,'stock_errors':['TEST stock']}
    enrich=AsyncMock(return_value={'ok':False,'needs_review':True,'variation_plan':plan,'reason':'TEST review'})
    monkeypatch.setattr(be,'enrich_product_by_sku',enrich)
    run(worker._tick()); run(worker._tick())
    assert enrich.await_count==1 and enrich.call_args.kwargs['allow_variations'] is True
    assert safe.enrich_pending.docs[0]['status']=='needs_review'
    assert safe.enrich_pending.docs[0]['variation_plan']==plan


def test_dropper_partial_plan_and_warning(safe,monkeypatch):
    products=Collection([{'sku':'TEST_DROP','raw_title':'TEST','raw_description':'Cores: Azul, Verde','price':5,'stock':5}])
    class DB:
        def __getitem__(self,key): return products
    monkeypatch.setattr(dp,'db',DB())
    monkeypatch.setattr(dp,'dropper_state',SimpleNamespace(stop_flag=False,current=None,processed=0,failed=0,success=0))
    monkeypatch.setattr(dp,'scrape_and_save',AsyncMock(side_effect=AssertionError('Scrape forbidden')))
    monkeypatch.setattr(dp,'ensure_dropper_supplier',AsyncMock(return_value={'id':99}))
    monkeypatch.setattr(dp,'_link_dropper_supplier',AsyncMock(return_value='created'))
    monkeypatch.setattr(bv,'_get_default_deposito_id',AsyncMock(return_value=99))
    def request(method,path,**kwargs):
        if method=='GET' and path=='/produtos': return response(data=[])
        if method=='POST' and path=='/produtos': return response(data={'id':1})
        return patch_response(method,path,**kwargs)
    monkeypatch.setattr(bv.bling_service,'bling_request',AsyncMock(side_effect=request))
    result=run(dp.prepare_or_create_bling_products(1,False))['items'][0]
    assert result['action']=='partial' and result['variation_plan']['status']=='review'
    assert result['variation_plan']['created']==2 and result['variation_plan']['stock_errors']
    assert dp.dropper_state.success==0 and dp.dropper_state.failed==1
    assert any(call.args[0]=='warning' for call in rv.add_log.call_args_list)


@pytest.mark.parametrize('fetch',[False,True])
def test_child_audit_embedded_or_fetched_and_inherited(safe,monkeypatch,fetch):
    child={'id':2,'codigo':'TEST_CHILD','preco':7,'estoque':{'saldoVirtualTotal':3},'variacao':{'nome':'Modelo:Sentado'}}
    parent={'id':1,'codigo':'TEST_PARENT','nome':'TEST pai','marca':'TEST Marca','preco':99,
            'estoque':{'saldoVirtualTotal':20},'variacoes':[child]}
    def request(method,path,**kwargs):
        assert method=='GET'
        if path=='/produtos':
            return response(data=[child] if kwargs['params']['codigo']=='TEST_CHILD' else [parent])
        if path=='/produtos/2': return response(data={**child,'preco':8,'estoque':{'saldoVirtualTotal':4}}) if fetch else response(503)
        return response(data=parent)
    monkeypatch.setattr(bv.bling_service,'bling_request',AsyncMock(side_effect=request))
    result=run(ea.inspect_sku('TEST_PARENT','magalu',1))
    fields={f['field']:f for f in result['rows'][0]['fields']}
    assert fields['SKU']['detail_value']=='TEST_CHILD'
    assert fields['Preço']['detail_value']==(8 if fetch else 7)
    assert fields['Estoque']['detail_value']==(4 if fetch else 3)
    assert fields['Marca']['detail_value']=='TEST Marca' and fields['Marca']['detail_origin'].startswith('pai')
    assert fields['SKU']['detail_origin']=='filho'


def test_magalu_saved_real_three_sku_coordinates():
    report=json.loads(Path('/app/test_reports/audit28_magalu.json').read_text())
    wb=load_workbook('/app/test_reports/export28_magalu.xlsx',data_only=True)
    assert [p['sku'] for p in report['products']]==['KA-329-5G','ZSS-011','CON-7434']
    checked=0; offset=0
    for product in report['products']:
        for idx,row in enumerate(product['rows']):
            for field in row['fields']:
                coordinate=field.get('sheet_column')
                if not coordinate: continue
                assert '!' in coordinate, coordinate
                sheet,cell=coordinate.split('!')
                actual=wb[sheet][cell].value
                assert (actual if actual is not None else '')==(field['sheet_value'] if field['sheet_value'] is not None else ''),(product['sku'],field,actual)
                if field['field']=='SKU': assert cell.endswith(str(5+offset+idx)) and actual==row['sku']
                if field['field'] in ('Estoque','Preço'): assert cell=='D'+str(4+offset+idx)
                checked+=1
        offset+=len(product['rows'])
    assert checked>30 and offset>3
    wb.close()


@pytest.mark.parametrize('balance,confirmed',[(None,False),(0,True),(5,True)])
def test_stock_only_unknown_zero_positive(safe,monkeypatch,balance,confirmed):
    parent={'id':1,'codigo':'TEST_STOCK','nome':'TEST','preco':5}
    if balance is not None: parent['estoque']={'saldoVirtualTotal':balance}
    group=run(me._build_parent_rows(parent,1,False,True))
    assert group['rows'][0]['ESTOQUE']==balance and group['rows'][0]['STOCK_CONFIRMED'] is confirmed
    j=job(('TEST_STOCK',)); j['in_stock_only']=True; safe.product_export_jobs.docs=[j]
    monkeypatch.setattr(me,'_find_full_by_sku',AsyncMock(return_value=parent))
    run(pe._run('TEST_JOB'))
    item=safe.product_export_snapshots.docs[0]
    assert len(item['rows'])==(1 if balance==5 else 0)
    unknown=[i for i in item['checks'][0]['issues'] if i['field']=='Estoque']
    assert bool(unknown)==(not confirmed)
    if not confirmed: assert 'não confirmado' in unknown[0]['reason']


def test_description_provenance_stock_filter_and_group_warnings(safe,monkeypatch):
    parent={'id':1,'codigo':'TEST_RAW','nome':'TEST','preco':5,'estoque':{'saldoVirtualTotal':20}}
    safe.product_raw.docs=[{'sku':'TEST_RAW','raw_description':'Cores: Azul (2 un), Verde (3 un)'}]
    group=run(me._build_parent_rows(parent,1,False,True))
    assert len(group['rows'])==2
    assert all(r['ROW_SOURCE']=='supplier_description' and r['STOCK_CONFIRMED'] is False for r in group['rows'])
    j=job(('TEST_RAW',)); j['in_stock_only']=True; safe.product_export_jobs.docs=[j]
    monkeypatch.setattr(me,'_find_full_by_sku',AsyncMock(return_value=parent))
    run(pe._run('TEST_JOB'))
    item=safe.product_export_snapshots.docs[0]
    assert item['rows']==[]
    issues=item['checks'][0]['issues']
    assert sum(i['field']=='Estoque' for i in issues)==2
    assert all(any(i['reason']==w for i in issues) for w in group['warnings'])


def test_existing_axes_no_synthetic_rows(safe):
    parent={'id':1,'codigo':'TEST_AXES','nome':'TEST','preco':99,'variacoes':[
        {'id':2,'codigo':'TEST_MODEL','variacao':{'nome':'Modelo:Sentado'},'estoque':{'saldoVirtualTotal':3}},
        {'id':3,'codigo':'TEST_MEASURE','variacao':{'nome':'Medida:500 ml'},'estoque':{'saldoVirtualTotal':0}}]}
    safe.product_raw.docs=[{'sku':'TEST_AXES','raw_description':'Cores: Azul, Verde'}]
    group=run(me._build_parent_rows(parent,1,False,True))
    assert [(r['SKU'],r['Atributo_variacao_1'],r['Valor_variacao_1']) for r in group['rows']]==[
        ('TEST_MODEL','Modelo','Sentado'),('TEST_MEASURE','Medida','500 ml')]
    assert len(group['warnings'])>0 and all(r['ROW_SOURCE']=='bling_child' for r in group['rows'])


@pytest.mark.parametrize('description,expected', [('Capacidades: 1,5L, 2,5L',['1,5L','2,5L']),('Capacidades: 1,5 L, 2,5 L',['1,5 L','2,5 L'])])
def test_decimal_capacity_options(description,expected):
    axis=next(a for a in analyze_variations(description).axes if a.axis=='Medida')
    assert [o.value for o in axis.options]==expected and axis.should_create