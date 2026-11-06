"""Robot decision, read-only audit and resumable exports; ALL Bling/Mongo IO MOCKED."""
import asyncio
import copy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from openpyxl import load_workbook
from io import BytesIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import robot_variations as rv
import bling_variations as bv
import dropper_bot as dp
import product_exports as pe
import export_audit as ea
import export_profiles as ep

def run(coro):
    return asyncio.run(coro)

def matches(doc, query):
    for key, val in query.items():
        actual = doc.get(key)
        if isinstance(val, dict):
            if '$in' in val and actual not in val['$in']: return False
            if '$ne' in val and actual == val['$ne']: return False
        elif actual != val: return False
    return True

class Cursor:
    def __init__(self, docs): self.docs = copy.deepcopy(docs)
    def sort(self, key, direction):
        self.docs.sort(key=lambda d: d.get(key, ''), reverse=direction == -1); return self
    def limit(self, count): self.docs = self.docs[:count]; return self
    async def to_list(self, count): return copy.deepcopy(self.docs[:count])

class Collection:
    def __init__(self, docs=()): self.docs = copy.deepcopy(list(docs)); self.indexes=[]
    def find(self, query, projection=None): return Cursor([d for d in self.docs if matches(d,query)])
    async def find_one(self, query, projection=None):
        return copy.deepcopy(next((d for d in self.docs if matches(d,query)),None))
    async def create_index(self, *args, **kwargs): self.indexes.append((args,kwargs))
    async def insert_one(self, doc):
        if doc.get('active') and any(d.get('active') for d in self.docs): raise DuplicateKeyError('active')
        self.docs.append(copy.deepcopy(doc))
    async def update_one(self, query, update, upsert=False):
        doc = next((d for d in self.docs if matches(d,query)),None)
        if doc is None:
            if not upsert: return SimpleNamespace(modified_count=0)
            doc = copy.deepcopy(query); self.docs.append(doc)
        if update.get('$set',{}).get('active') and any(d is not doc and d.get('active') for d in self.docs):
            raise DuplicateKeyError('active')
        doc.update(copy.deepcopy(update.get('$set',{})))
        return SimpleNamespace(modified_count=1)
    async def update_many(self, query, update):
        for doc in self.docs:
            if matches(doc,query): doc.update(copy.deepcopy(update['$set']))
    async def count_documents(self, query): return sum(matches(d,query) for d in self.docs)

@pytest.fixture
def isolated(monkeypatch):
    db = SimpleNamespace(robot_variation_decisions=Collection(), product_export_jobs=Collection(),
                         product_export_snapshots=Collection(), product_raw=Collection())
    for mod in (rv, pe): monkeypatch.setattr(mod,'db',db)
    for mod in (rv,bv,dp): monkeypatch.setattr(mod,'add_log',AsyncMock())
    guard = AsyncMock(side_effect=AssertionError('Unexpected Bling IO'))
    monkeypatch.setattr(rv.bling_service,'bling_request',guard)
    monkeypatch.setattr(pe.exporter,'db',db)
    monkeypatch.setattr(pe.exporter,'_ai_enhance',AsyncMock(side_effect=AssertionError('AI forbidden')))
    monkeypatch.setattr(pe,'_launch',lambda job_id: None)
    return db

def response(code=200, data=None):
    return SimpleNamespace(status_code=code,json=lambda:{'data':data},text='TEST failure')

def test_plan_no_cartesian_and_preserve(isolated):
    text='Cores: Azul, Verde. Tamanhos: P, M'
    assert rv.build_variation_plan(text)['status']=='review'
    for current in ({'formato':'V'},{'idProdutoPai':1},{'variacoes':[{'id':2}]}):
        assert rv.build_variation_plan('Cores: Azul, Verde',current=current)['status']=='preserved'
    assert rv.build_variation_plan('Cores: Azul, Verde',allow_create=False)['status']=='preview'

def test_proddp2089_single_model_no_prose(isolated):
    product=dp._normalize_product({'sku':'TEST_PRODDP2089','title':'Suporte para monitor notebook',
        'description':'Modelo: Sentado Quantidade: 1\nSuporte ideal para monitor, notebook e computador.', 'price':12})
    axis=next(a for a in product['variation_plan']['analysis']['axes'] if a['axis']=='Modelo')
    assert [o['value'] for o in axis['options']]==['Sentado']
    assert not axis['should_create'] and product['variations']==[]
    assert '\n' in product['raw_description']

def test_ensure_returns_tuple_no_image_override(isolated,monkeypatch):
    import bling_enrichment as be
    decision={}
    result=run(be._ensure_variations_from_raw(1,{'id':1,'codigo':'TEST_X'},'Cor única: Preto',[],
                  'TEST_X',image_inspection={'colors':['Azul','Verde']},decision=decision))
    assert isinstance(result,tuple) and result[1]==0 and decision['status']=='no_variations'

def test_failed_refresh_blocks_writes(isolated,monkeypatch):
    mock=AsyncMock(return_value=response(503))
    monkeypatch.setattr(rv.bling_service,'bling_request',mock)
    plan=run(rv.apply_variation_plan(1,{'id':1,'codigo':'TEST_X'},'Cores: Azul, Verde','','TEST_X',allow_create=True))
    assert plan['status']=='error' and plan['created']==0
    assert [c.args[0] for c in mock.call_args_list]==['GET']

def test_stock_partial_exact_names_descriptive_codes(isolated,monkeypatch):
    async def request(method,path,**kwargs):
        if method=='PATCH':
            vars=kwargs['json']['variacoes']
            assert [v['codigo'] for v in vars]==['TEST_X-COR-AZUL','TEST_X-COR-AZUL-CLARO','TEST_X-COR-VERDE']
            return response(data={'variations':{'saved':[{'id':i+2,'nomeVariacao':v['variacao']['nome']} for i,v in enumerate(vars)]}})
        if method=='POST':
            assert path=='/estoques' and kwargs['json']['produto']['id']==1 and kwargs['json']['quantidade']==0
            return response(data={})
        assert method=='GET'; return response(data={'id':1,'codigo':'TEST_X','nome':'TEST produto'})
    monkeypatch.setattr(rv.bling_service,'bling_request',AsyncMock(side_effect=request))
    stock=AsyncMock(return_value={'ok':True,'failed_ids':[]}); monkeypatch.setattr(bv,'_set_children_stock',stock)
    monkeypatch.setattr(bv,'_get_default_deposito_id',AsyncMock(return_value=99))
    plan=run(rv.apply_variation_plan(1,{'id':1,'codigo':'TEST_X'},
        'Cores: Azul (esgotado), Azul Claro (3 un), Verde','','TEST_X',total_stock=10,allow_create=True))
    assert plan['status']=='applied'
    assert [(c.args[0][0],c.args[1]) for c in stock.call_args_list]==[(2,0),(3,3),(4,7)]

def test_stock_write_failure_must_not_claim_applied(isolated,monkeypatch):
    async def request(method,path,**kwargs):
        if method=='GET': return response(data={'id':1,'codigo':'TEST_X','nome':'TEST'})
        if method=='PATCH': return response(data={'variations':{'saved':[{'id':2,'nomeVariacao':'Cor:Azul'},{'id':3,'nomeVariacao':'Cor:Verde'}]}})
        return response(503)
    monkeypatch.setattr(rv.bling_service,'bling_request',AsyncMock(side_effect=request))
    monkeypatch.setattr(bv,'_get_default_deposito_id',AsyncMock(return_value=99))
    plan=run(rv.apply_variation_plan(1,{'id':1,'codigo':'TEST_X'},'Cores: Azul (2 un), Verde (3 un)',
         '', 'TEST_X',total_stock=5,allow_create=True))
    assert plan['status'] in {'error','review'}, plan

def job(skus=('TEST_A','TEST_B')):
    return {'id':'TEST_JOB','active':True,'status':'running','skus':list(skus),
            'destinations':[ep.PLATFORMS[0]],'in_stock_only':False}

def test_export_retry_no_duplicate_and_startup_preserves(isolated,monkeypatch):
    async def scenario():
        await isolated.product_export_jobs.insert_one(job())
        find=AsyncMock(side_effect=[{'codigo':'TEST_A'},RuntimeError('TEST unavailable')])
        monkeypatch.setattr(pe.exporter,'_find_full_by_sku',find)
        monkeypatch.setattr(pe.exporter,'_build_parent_rows',AsyncMock(return_value={'rows':[{'SKU':'TEST_A'}],'warnings':[]}))
        await pe._run('TEST_JOB')
        assert (await pe._job('TEST_JOB'))['status']=='error'
        assert len(isolated.product_export_snapshots.docs)==2
        find.side_effect=None; find.return_value={'codigo':'TEST_B'}
        await pe.resume_job('TEST_JOB'); await pe._run('TEST_JOB')
        assert (await pe._job('TEST_JOB'))['status']=='completed'
        assert len(isolated.product_export_snapshots.docs)==2 and find.await_count==3
        isolated.product_export_jobs.docs[0].update(active=True,status='pausing')
        snapshots=copy.deepcopy(isolated.product_export_snapshots.docs)
        await pe.initialize_exports()
        assert isolated.product_export_snapshots.docs==snapshots
        assert (await pe._job('TEST_JOB'))['status']=='paused'
        assert any(k.get('partialFilterExpression')=={'active':True} for a,k in isolated.product_export_jobs.indexes)
    run(scenario())

def test_export_mutual_exclusion_and_resume_cas(isolated):
    async def scenario():
        await isolated.product_export_jobs.insert_one(job())
        with pytest.raises(HTTPException) as exc:
            await pe.create_job(pe.ExportRequest(destinations=['kwai'],skus=['TEST_OTHER']))
        assert exc.value.status_code==409
        isolated.product_export_jobs.docs[0].update(active=False,status='paused')
        results=await asyncio.gather(pe.resume_job('TEST_JOB'),pe.resume_job('TEST_JOB'),return_exceptions=True)
        assert sum(isinstance(r,dict) for r in results)==1
        failure=next(r for r in results if isinstance(r,HTTPException))
        assert failure.status_code==409
    run(scenario())

def test_stop_miditem_resumes_completed_snapshot(isolated,monkeypatch):
    async def scenario():
        await isolated.product_export_jobs.insert_one(job())
        async def find(sku):
            await pe.stop_job('TEST_JOB'); return {'codigo':sku}
        monkeypatch.setattr(pe.exporter,'_find_full_by_sku',AsyncMock(side_effect=find))
        monkeypatch.setattr(pe.exporter,'_build_parent_rows',AsyncMock(return_value={'rows':[{'SKU':'TEST_A'}],'warnings':[]}))
        await pe._run('TEST_JOB')
        assert (await pe._job('TEST_JOB'))['status']=='paused'
        assert len(isolated.product_export_snapshots.docs)==1
    run(scenario())

def test_unknown_stock_is_pending_not_confirmed_zero(isolated,monkeypatch):
    async def scenario():
        await isolated.product_export_jobs.insert_one(job(('TEST_UNKNOWN',)))
        monkeypatch.setattr(pe.exporter,'_find_full_by_sku',AsyncMock(return_value={'codigo':'TEST_UNKNOWN','nome':'TEST'}))
        await pe._run('TEST_JOB')
        item=isolated.product_export_snapshots.docs[0]
        issues=item['checks'][0]['issues']
        assert any(i['field']=='Estoque' for i in issues), issues
    run(scenario())

def test_child_audit_compares_child_not_parent(isolated,monkeypatch):
    async def request(method,path,**kwargs):
        assert method=='GET'
        if path=='/produtos': return response(data=[{'id':1,'codigo':'TEST_PARENT','preco':99}])
        return response(data={'id':1,'codigo':'TEST_PARENT','nome':'TEST','preco':99,
            'estoque':{'saldoVirtualTotal':20},'variacoes':[{'id':2,'codigo':'TEST_CHILD','preco':7,
            'estoque':{'saldoVirtualTotal':3},'variacao':{'nome':'Cor:Azul'}}]})
    monkeypatch.setattr(ea.bling_service,'bling_request',AsyncMock(side_effect=request))
    product=run(ea.inspect_sku('TEST_PARENT','shopee',1))
    fields={f['field']:f for f in product['rows'][0]['fields']}
    assert fields['SKU']['detail_value']=='TEST_CHILD'
    assert fields['Preço']['detail_value']==7 and fields['Estoque']['detail_value']==3

@pytest.mark.parametrize('platform',['shopee','amazon','magalu','kwai'])
def test_snapshot_more_than_50_and_openable(isolated,platform):
    rows=[{'SKU':f'TEST_{i}','PARENT_SKU':f'TEST_{i}','TITULO_PRODUTO':'TEST',
           'NCM':'85444200','ESTOQUE':i,'PREÇO POR':2} for i in range(61)]
    content,ext=ep.snapshot_workbook(platform,rows)
    wb=load_workbook(BytesIO(content),data_only=True,keep_vba=ext=='xlsm')
    sheet=wb['PRODUTO'] if platform=='magalu' else wb['Conferencia-nao-oficial'] if platform=='kwai' else wb['Modelo']
    values=[c.value for row in sheet for c in row]
    assert 'TEST_60' in values

def test_new_model_measure_axes_preserved_in_export(isolated):
    assert pe.exporter._variation_value({'variacao':{'nome':'Modelo:Sentado'}})==('Modelo','Sentado')
    assert pe.exporter._variation_value({'variacao':{'nome':'Medida:500 ml'}})==('Medida','500 ml')

@pytest.mark.parametrize('mode',['dry','failed_read','existing','new'])
def test_dropper_safe_import_modes(isolated,monkeypatch,mode):
    products=Collection([{'sku':'TEST_DROP','raw_title':'TEST Produto','raw_description':'Cores: Azul, Verde',
                         'price':5,'stock':10}])
    class FakeDB:
        def __getitem__(self,key): return products
    monkeypatch.setattr(dp,'db',FakeDB())
    monkeypatch.setattr(dp,'dropper_state',SimpleNamespace(stop_flag=False,current=None,processed=0,failed=0,success=0))
    monkeypatch.setattr(dp,'scrape_and_save',AsyncMock(side_effect=AssertionError('Scrape forbidden')))
    supplier=AsyncMock(return_value={'id':99})
    monkeypatch.setattr(dp,'ensure_dropper_supplier',supplier)
    monkeypatch.setattr(dp,'_link_dropper_supplier',AsyncMock(return_value='created'))
    apply=AsyncMock(return_value={'status':'applied','applied':True})
    monkeypatch.setattr(dp,'apply_variation_plan',apply)
    async def request(method,path,**kwargs):
        if method=='GET':
            if mode=='failed_read': return response(503)
            return response(data=[{'id':1,'codigo':'TEST_DROP'}] if mode=='existing' else [])
        assert mode=='new' and method=='POST' and path=='/produtos'
        return response(data={'id':2})
    bling=AsyncMock(side_effect=request); monkeypatch.setattr(dp.bling_service,'bling_request',bling)
    if mode=='failed_read':
        with pytest.raises(RuntimeError): run(dp.prepare_or_create_bling_products(1,False))
    else:
        result=run(dp.prepare_or_create_bling_products(1,mode=='dry'))
        assert result['items'][0]['action']=={'dry':'would_create','existing':'exists','new':'created'}[mode]
    if mode=='new': assert apply.await_count==1
    else:
        assert apply.await_count==0
        assert all(c.args[0]=='GET' for c in bling.call_args_list)
    if mode=='dry': assert supplier.await_count==0

def test_snapshot_download_does_not_query_bling(isolated,monkeypatch):
    async def scenario():
        saved=job(('TEST_A',)); saved.update(status='completed',active=False)
        await isolated.product_export_jobs.insert_one(saved)
        await isolated.product_export_snapshots.insert_one({'job_id':'TEST_JOB','sku':'TEST_A','position':1,
                     'status':'review','rows':[{'SKU':'TEST_A','NCM':'85444200'}],'checks':[]})
        guard=AsyncMock(side_effect=AssertionError('Snapshot must not requery Bling'))
        monkeypatch.setattr(pe.exporter,'_find_full_by_sku',guard)
        original=copy.deepcopy(isolated.product_export_snapshots.docs)
        for _ in range(2):
            result=await pe.download('TEST_JOB','shopee')
            chunks=[chunk async for chunk in result.body_iterator]
            assert b''.join(chunks).startswith(b'PK')
        assert guard.await_count==0 and isolated.product_export_snapshots.docs==original
    run(scenario())