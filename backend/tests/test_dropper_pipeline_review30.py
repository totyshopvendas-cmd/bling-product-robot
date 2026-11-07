"""Dropper complete pipeline safety: ALL database/Bling/LLM/supplier IO MOCKED."""
import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from .test_delivery28_isolated import Collection, response, run
import dropper_bot as bot
import dropper_pipeline as pipe
import dropper_stock as stock
import dropper_capture as capture
import dropper_content as content
import bling_variations as bv
from dropper_facts import extract_facts, detector_text
from robot_variations import build_variation_plan

REAL_LINK = bot._link_dropper_supplier


class DB:
    def __init__(self, products=()):
        self.products = Collection(products)
        self.dropper_runs = Collection()
        self.dropper_before_changes = Collection()
        self.dropper_content = Collection()
    def __getitem__(self, _): return self.products


def product():
    text = ('Marca Monseg Categoria Calçado Classe Bronze EAN 2005400969580 NCM 6404.11.00 ESTOQUE 155\n'
            'Variações inclusas:\n' + '\n'.join(f'{size} — SKU ProdDP{2500+size} {qty} un' for size,qty in zip(range(33,44),[9,10,19,15,24,26,24,13,5,7,3])) + '\nDESCRIÇÃO\nMaterial: couro\nTEST_Descrição comprovada')
    return {'sku':'TEST_PRODDP2404', 'dropper_id':'2404','raw_title':'TEST_Sapato Monseg', 'raw_description':text,
            'images':['https://cdn.example.org/catalogo/sapato.jpg'],'cost':37.65,'facts':extract_facts(text)}


@pytest.fixture(autouse=True)
def safe(monkeypatch):
    db = DB([product()])
    for mod in (pipe, bot, content): monkeypatch.setattr(mod,'db',db)
    monkeypatch.setattr(bot,'dropper_state',bot.DropperState())
    monkeypatch.setattr(bot,'add_log',AsyncMock())
    monkeypatch.setattr(bv,'add_log',AsyncMock())
    monkeypatch.setattr(pipe.bling_service,'bling_request',AsyncMock(side_effect=AssertionError('Unmocked Bling forbidden')))
    monkeypatch.setattr(pipe,'refresh_products',AsyncMock(side_effect=lambda docs,state: docs))
    monkeypatch.setattr(pipe,'verify_image',AsyncMock(return_value=True))
    monkeypatch.setattr(pipe,'missing_images',AsyncMock(return_value=[]))
    monkeypatch.setattr(bot,'ensure_dropper_supplier',AsyncMock(return_value={'id':99}))
    monkeypatch.setattr(bot,'_link_dropper_supplier',AsyncMock(return_value='updated'))
    monkeypatch.setattr(content.enrichment,'_list_bling_categories',AsyncMock(return_value=[]))
    monkeypatch.setattr(content,'LlmChat',lambda **kw: (_ for _ in ()).throw(AssertionError('Unmocked AI forbidden')))
    return db


def prepared(entries=(), issues=()):
    return {'payload':{'nome':'TEST_Sapato','marca':'Monseg'}, 'issues':list(issues), 'photos':1,'stock':155,
            'variation_plan':{'status':'ready' if entries else 'no_variations','entries':list(entries)},'content_mode':'source'}


def setup_apply(monkeypatch, entries=(), extra_children=(), patch_issues=()):
    children=[{'id':i+2,'codigo':f'TEST_{e["value"]}','variacao':{'nome':f'{e["axis"]}:{e["value"]}'}} for i,e in enumerate(entries)] + list(extra_children)
    parent={'id':1,'codigo':'TEST_PARENT','nome':'TEST_Sapato','formato':'V' if children else 'S','variacoes':children}
    async def full(pid):
        return copy.deepcopy(parent if pid==1 else {'id':pid,'gtin':'12345670','tributacao':{'origem':2}})
    monkeypatch.setattr(pipe,'full_product',AsyncMock(side_effect=full))
    patch=AsyncMock(return_value=list(patch_issues)); monkeypatch.setattr(pipe,'_patch',patch)
    monkeypatch.setattr(pipe,'resolve_deposit',AsyncMock(return_value=99))
    balance=AsyncMock(return_value={'verified':True}); monkeypatch.setattr(pipe,'set_balance',balance)
    return parent,patch,balance


def test_structured_sizes_colors_and_blockers():
    p=product(); facts=p['facts']; plan=build_variation_plan(detector_text(p))
    assert len(facts['children'])==11 and sum(c['stock'] for c in facts['children'])==155
    assert plan['status']=='ready' and [e['value'] for e in plan['entries']]==[str(i) for i in range(33,44)]
    assert [e['stock'] for e in plan['entries']]==[9,10,19,15,24,26,24,13,5,7,3]
    colors=extract_facts('Variações inclusas: ROSA — SKU ProdDP2024 141 un AZUL — SKU ProdDP2025 144 un\nDESCRIÇÃO\nTEST')
    assert [(c['value'],c['stock']) for c in colors['children']]==[('Rosa',141),('Azul',144)]
    p['raw_description']+='\nEnvio aleatório.'
    assert build_variation_plan(detector_text(p))['status']=='no_variations'
    assert build_variation_plan('Cores: Azul, Verde\nTamanhos: 33, 34')['status']=='review'


def test_catalogo_images_kept_private_images_rejected():
    urls=['https://cdn.example.org/catalogo/sapato.jpg','https://cdn.example.org/logo.png','https://cdn.example.org/icons/cart.jpg']
    assert bot._image_list({'images':urls})==urls[:1]
    for u in ('https://127.0.0.1/a.jpg','http://cdn.example.org/a.jpg','https://user:secret@cdn.example.org/a.jpg'):
        assert run(capture.verify_image(u)) is False


@pytest.mark.parametrize('mode',['failed_get','missing_repair','dry'])
def test_pipeline_gates_and_persistence(safe,monkeypatch,mode):
    monkeypatch.setattr(bot,'_bling_product_exists',AsyncMock(side_effect=RuntimeError('GET failed') if mode=='failed_get' else None,return_value=None))
    monkeypatch.setattr(pipe,'prepare',AsyncMock(return_value=prepared()))
    apply=AsyncMock(side_effect=AssertionError('Write forbidden')); monkeypatch.setattr(pipe,'apply_product',apply)
    result=run(pipe.run_pipeline(1,dry_run=mode=='dry',repair_only=mode=='missing_repair'))
    assert result['items'][0]['action']==('would_create' if mode=='dry' else 'error')
    assert safe.dropper_runs.docs[0]['items']==result['items'] and apply.await_count==0
    assert bot.ensure_dropper_supplier.await_count==0


def test_start_single_job_contract(monkeypatch):
    async def scenario():
        monkeypatch.setattr(bot,'_run_import',AsyncMock())
        req=bot.DropperRunRequest(skus=[' proddp2404 ','PRODDP2404'],repair_only=True)
        first=await bot.import_start(req)
        assert first['started'] and bot.dropper_state.state=='running'
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc: await bot.import_start(req)
        assert exc.value.status_code==409
        await bot.dropper_state.task
        assert bot._run_import.call_args.args==(5,True,['PRODDP2404'],True)
    run(scenario())
    from pydantic import ValidationError
    with pytest.raises(ValidationError): bot.DropperRunRequest(skus=['PRODDP2404']*21)


def test_zero_children_gtin_origin_images_preserved(safe,monkeypatch):
    entries=[{'axis':'Tamanho','value':'33','stock':0},{'axis':'Tamanho','value':'34','stock':10}]
    parent,patch,balance=setup_apply(monkeypatch,entries)
    result=run(pipe.apply_product(product(),parent,prepared(entries)))
    assert result['action']=='repaired' and result['variation_plan']['stock_confirmed']
    assert [c.args[1] for c in balance.call_args_list]==[0,10]
    for call in patch.call_args_list[1:]:
        assert 'gtin' not in call.args[1] and call.args[1]['tributacao']['origem']==2
    assert len(safe.dropper_before_changes.docs)==3
    assert {record['product_id'] for record in safe.dropper_before_changes.docs}=={1,2,3}


def test_unknown_or_unmatched_stock_preserved(monkeypatch):
    entries=[{'axis':'Tamanho','value':'33','stock':None},{'axis':'Tamanho','value':'34','stock':10}]
    parent,_,balance=setup_apply(monkeypatch,entries)
    result=run(pipe.apply_product(product(),parent,prepared(entries)))
    assert result['action']=='partial' and balance.await_count==0
    entries[0]['stock']=9; parent['variacoes'][0]['variacao']['nome']='Cor:33'
    monkeypatch.setattr(pipe,'full_product',AsyncMock(return_value=parent))
    result=run(pipe.apply_product(product(),parent,prepared(entries)))
    assert result['action']=='partial' and balance.await_count==0


def test_stock_balance_read_before_write_read_after(monkeypatch):
    request=AsyncMock(return_value=response(data={})); monkeypatch.setattr(stock.bling_service,'bling_request',request)
    monkeypatch.setattr(stock,'read_balance',AsyncMock(side_effect=[5,0]))
    result=run(stock.set_balance(1,0,'TEST',99))
    assert result=={'before':5,'after':0,'deposit_id':99,'verified':True}
    assert request.call_args.kwargs['json']['operacao']=='B' and request.call_args.kwargs['json']['quantidade']==0
    request.reset_mock(); monkeypatch.setattr(stock,'read_balance',AsyncMock(side_effect=[0,0]))
    assert run(stock.set_balance(1,0,'TEST',99))['verified'] and request.await_count==0
    monkeypatch.setattr(stock,'read_balance',AsyncMock(side_effect=[1,9]))
    with pytest.raises(RuntimeError,match='diverge'): run(stock.set_balance(1,0,'TEST',99))
    with pytest.raises(RuntimeError,match='Quantidade'): run(stock.set_balance(1,None,'TEST',99))


def test_deposit_unique_and_unknown_balance(monkeypatch):
    monkeypatch.setattr(stock,'_data',AsyncMock(return_value=[{'id':1,'padrao':True},{'id':2}]))
    assert run(stock.resolve_deposit())==1
    monkeypatch.setattr(stock,'_data',AsyncMock(return_value=[{'id':1},{'id':2}]))
    with pytest.raises(RuntimeError): run(stock.resolve_deposit())
    monkeypatch.setattr(stock,'_data',AsyncMock(return_value=[]))
    with pytest.raises(RuntimeError): run(stock.read_balance(1,99))


def test_create_variations_no_legacy_stock(monkeypatch):
    calls=[]
    def req(method,path,**kw):
        calls.append((method,path,kw))
        if method=='PATCH': return response(data={'variations':{'saved':[{'id':2,'nomeVariacao':'Tamanho:33'},{'id':3,'nomeVariacao':'Tamanho:34'}]}})
        return response(data={'id':1,'codigo':'TEST_PARENT'})
    monkeypatch.setattr(bv.bling_service,'bling_request',AsyncMock(side_effect=req))
    read=AsyncMock(side_effect=AssertionError('Legacy read forbidden')); monkeypatch.setattr(bv,'_read_parent_stock_with_retry',read)
    balance=AsyncMock(side_effect=AssertionError('Legacy balance forbidden')); monkeypatch.setattr(bv,'rebalance_children_stock',balance)
    result=run(bv.create_variations(1,{'id':1,'codigo':'TEST_PARENT'},['33','34'],apply_stock=False,preserve_existing=True,descriptive_codes=True))
    assert result['created']==2 and not any(m=='POST' for m,_,_ in calls)
    assert read.await_count==balance.await_count==0


def test_verification_rejects_wrong_photos_and_dimensions():
    payload={'dimensoes':{'altura':10,'largura':20,'profundidade':30},'midia':{'imagens':{'imagensURL':[{'link':'https://cdn.example.org/correct.jpg'}]}}}
    actual={'dimensoes':{'altura':1,'largura':2,'profundidade':3},'midia':{'imagens':{'internas':[{'link':'https://cdn.example.org/unrelated.jpg'}]}}}
    errors=pipe.verify_payload(actual,payload)
    assert errors, 'Wrong dimensions and unrelated existing image accepted as verified'


def test_refresh_failure_persisted_and_no_stale_preview(safe,monkeypatch):
    safe.dropper_runs.docs=[{'id':'TEST_OLD','items':[{'sku':'TEST_OLD','action':'would_repair'}],'updated_at':'1'}]
    monkeypatch.setattr(pipe,'refresh_products',AsyncMock(side_effect=RuntimeError('TEST login failed')))
    run(bot._run_import(1,True,['TEST_PRODDP2404'],True))
    assert len(safe.dropper_runs.docs)==2, 'Global source refresh failure not persisted'


def test_status_does_not_resurrect_stale_preview(safe,monkeypatch):
    class StatusCollection(Collection):
        async def find_one(self,*args,**kwargs): return await super().find_one(*args[:2])
    safe.dropper_runs=StatusCollection([{'id':'TEST_OLD','items':[{'sku':'TEST_OLD','action':'would_repair'}]}])
    safe.products=StatusCollection()
    bot.dropper_state.state='error'; bot.dropper_state.message='TEST current source failure'
    result=run(bot.status())
    assert result['last_preview']==[], 'Failed current run displays unrelated earlier approved preview'


def test_child_patch_failure_must_not_claim_plan_applied(monkeypatch):
    entries=[{'axis':'Tamanho','value':'33','stock':0},{'axis':'Tamanho','value':'34','stock':10}]
    parent,_,_=setup_apply(monkeypatch,entries,patch_issues=['TEST photo write not confirmed'])
    result=run(pipe.apply_product(product(),parent,prepared(entries)))
    assert result['action']=='partial'
    assert result['variation_plan']['status']!='applied', 'Failed child photo payload still claims variations applied'


def test_detail_cost_not_unrelated_last_currency(monkeypatch):
    p=SimpleNamespace(url='https://dropper.dropping.com.br/cliente/produtos/2404',evaluate=AsyncMock(return_value={
        'title':'TEST_Sapato Monseg','text':'Carteira: R$ 41,69\nProdDP2404\nSEU CUSTO DE COMPRA R$ 37,65\nESTOQUE 155\nDESCRIÇÃO\nTEST Sapato\nEntrega R$ 9,99',
        'url':'https://dropper.dropping.com.br/cliente/produtos/2404','images':['https://cdn.example.org/catalogo/p.jpg']}))
    result=run(bot._collect_detail_product(p))
    assert result['cost']==37.65, 'Cost comes from unrelated final page currency'


def test_rich_content_avoids_ai_and_cache_reused(safe):
    p=product(); p['facts']['description']='\n'.join('- TEST comprovado '+str(i)+' descrição técnica longa e detalhada.' for i in range(8))
    first=run(content.content_for(p,False)); second=run(content.content_for(p,False))
    assert first==second and first['mode']=='source' and len(first['bullets'])==8
    assert content.enrichment._list_bling_categories.await_count==1 and len(safe.dropper_content.docs)==1


def test_unknown_child_prevents_parent_conversion(monkeypatch):
    entries=[{'axis':'Tamanho','value':'33','stock':None},{'axis':'Tamanho','value':'34','stock':10}]
    parent,_,_=setup_apply(monkeypatch)
    create=AsyncMock(return_value={'created':0}); monkeypatch.setattr(bv,'create_variations',create)
    result=run(pipe.apply_product(product(),parent,prepared(entries)))
    assert result['action']=='partial'
    assert create.await_count==0, 'Unknown child stock still converts parent with actionEstoque=Z'


def test_new_product_apply_mocked_bling(safe,monkeypatch):
    store={}
    def request(method,path,**kw):
        if method=='POST' and path=='/produtos':
            store.update(copy.deepcopy(kw['json']),id=1)
            return response(data={'id':1})
        assert method=='GET' and path=='/produtos/1'
        return response(data=copy.deepcopy(store))
    monkeypatch.setattr(pipe.bling_service,'bling_request',AsyncMock(side_effect=request))
    monkeypatch.setattr(pipe,'resolve_deposit',AsyncMock(return_value=99))
    monkeypatch.setattr(pipe,'set_balance',AsyncMock(return_value={'verified':True,'after':0}))
    prep=prepared(); prep['payload']['preco']=85.5; prep['stock']=0
    result=run(pipe.apply_product(product(),{},prep))
    assert result['action']=='created' and result['product_id']==1
    assert store['codigo']=='TEST_PRODDP2404' and store['preco']==85.5
    assert pipe.set_balance.call_args.args[1]==0
    assert bot._link_dropper_supplier.await_count==1


def test_new_product_missing_stock_blocks_all_writes(monkeypatch):
    prep=prepared(); prep['stock']=None; prep['payload']['preco']=85.5
    with pytest.raises(RuntimeError,match='Novo cadastro bloqueado'): run(pipe.apply_product(product(),{},prep))
    assert pipe.bling_service.bling_request.await_count==0 and bot.ensure_dropper_supplier.await_count==0


def test_supplier_link_requires_readback(monkeypatch):
    request=AsyncMock(side_effect=[response(data=[]),response(data={})])
    monkeypatch.setattr(bot.bling_service,'bling_request',request)
    result=run(REAL_LINK(1,product(),99))
    assert result!='created', 'POST200 with no stored supplier link accepted without any GET readback'


def test_ai_nonstream_json_parse_cache(safe,monkeypatch):
    sent=AsyncMock(return_value='```json\n{"short":"TEST confirmed short", "bullets":["TEST fact"]}\n```')
    class Chat:
        def with_model(self,*args): return self
        send_message=sent
    monkeypatch.setattr(content,'LlmChat',lambda **kwargs: Chat())
    monkeypatch.setattr(content.enrichment,'EMERGENT_LLM_KEY','TEST_MOCK_KEY')
    p=product(); first=run(content.content_for(p,False)); second=run(content.content_for(p,False))
    assert first==second and first['mode']=='ai' and first['short']=='TEST confirmed short'
    assert first['bullets']==['- TEST fact'] and sent.await_count==1