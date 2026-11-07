"""Final Dropper safety contracts; all HTTP, Mongo and supplier writes MOCKED."""
import copy
import os
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from PIL import Image, ImageDraw
import requests
from dotenv import load_dotenv
import dropper_images as images
from .test_dropper_pipeline_review30 import safe as safe, product, prepared, setup_apply, REAL_LINK
from .test_delivery28_isolated import response, run
import dropper_pipeline as pipe
import dropper_stock as stock
import bling_variations as bv


def mock_images(monkeypatch, assets):
    calls=[]
    class Reply:
        is_redirect=False
        status_code=200
        headers={'content-type':'image/jpeg'}
        def __init__(self,url): self.data=assets[url]; calls.append(url)
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
        async def aiter_bytes(self): yield self.data
    class Client:
        def __init__(self,**kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
        def stream(self,method,url): return Reply(url)
    monkeypatch.setattr(images.httpx,'AsyncClient',Client)
    monkeypatch.setattr(images,'_cache',{})
    return calls


def photo(size=(800,600), reverse=False):
    im=Image.new('RGB',size,'white'); d=ImageDraw.Draw(im)
    w,h=size
    for n in range(12):
        x=(n*61)%w; y=(n*97)%h
        if reverse: x=w-x-50
        d.rectangle((x,y,x+45,y+30),fill=('red' if n%2 else 'blue'))
    return im


def encoded(im,fmt='PNG',**kw):
    out=BytesIO(); im.save(out,format=fmt,**kw); return out.getvalue()


def test_reencoded_and_unrelated_same_colors(monkeypatch):
    a='https://dropper.dropping.com.br/a.png'; b='https://orgbling.s3.amazonaws.com/b.jpg'; c='https://orgbling.s3.amazonaws.com/c.jpg'
    original=photo()
    mock_images(monkeypatch,{a:encoded(original),b:encoded(original.resize((400,300)),'JPEG',quality=92),c:encoded(photo(reverse=True),'JPEG')})
    assert run(images.missing_images([a],[c]))==[a]
    fa=run(images.fingerprint(a)); fb=run(images.fingerprint(b))
    print('Reencoded distances pHash,dHash,color,aspect:',fa[1]-fb[1],fa[2]-fb[2],fa[4]-fb[4],abs(fa[3]-fb[3]))
    assert run(images.missing_images([a],[b]))==[]


def test_signed_cache_expiry(monkeypatch):
    a='https://orgbling.s3.amazonaws.com/a.png?signature=1'; b=a.replace('=1','=2')
    calls=mock_images(monkeypatch,{a:encoded(photo()),b:encoded(photo())})
    clock=[1.0]; monkeypatch.setattr(images.time,'monotonic',lambda:clock[0])
    assert run(images.fingerprint(a)) is not None
    assert run(images.fingerprint(b)) is not None and len(calls)==1
    clock[0]=602
    assert run(images.fingerprint(b)) is not None and len(calls)==2


def test_trust_guard_applies_even_with_cached_path(monkeypatch):
    a='https://orgbling.s3.amazonaws.com/a.png'
    mock_images(monkeypatch,{a:encoded(photo())})
    assert run(images.fingerprint(a)) is not None
    assert run(images.fingerprint(a.replace('https:','http:'))) is None


def test_cache_at_most_512(monkeypatch):
    a='https://orgbling.s3.amazonaws.com/a.png'
    mock_images(monkeypatch,{a:encoded(photo())})
    images._cache.update({str(i):(0,None) for i in range(512)})
    run(images.fingerprint(a))
    assert len(images._cache)<=512


@pytest.mark.parametrize('kind',['bytes','pixels','untrusted'])
def test_image_guards(monkeypatch,kind):
    a='https://orgbling.s3.amazonaws.com/a.png'
    data=b'x'*12_000_001 if kind=='bytes' else encoded(Image.new('RGB',(5001,5000))) if kind=='pixels' else encoded(photo())
    calls=mock_images(monkeypatch,{a:data})
    target='https://untrusted.example.org/a.png' if kind=='untrusted' else a
    assert run(images.fingerprint(target)) is None
    if kind=='untrusted': assert not calls


@pytest.mark.parametrize('row,expected',[({'saldoFisicoTotal':0},0),({'saldoFisicoTotal':9},9),({'saldoFisico':0},0),({},None)])
def test_actual_stock_shape(monkeypatch,row,expected):
    monkeypatch.setattr(stock,'_data',AsyncMock(return_value=[{'produto':{'id':1},**row}]))
    if expected is None:
        with pytest.raises(RuntimeError,match='não confirmado'): run(stock.read_balance(1,99))
    else: assert run(stock.read_balance(1,99))==expected


def test_stock_post_only_difference_get_verified(monkeypatch):
    calls=[]; balance=[9]
    def request(method,path,**kw):
        calls.append((method,path))
        if method=='GET': return response(data=[{'produto':{'id':1},'saldoFisicoTotal':balance[0]}])
        assert method=='POST' and kw['json']['quantidade']==0
        balance[0]=0; return response(data={})
    monkeypatch.setattr(stock.bling_service,'bling_request',AsyncMock(side_effect=request))
    assert run(stock.set_balance(1,0,'TEST_STOCK',99))['after']==0
    assert [c[0] for c in calls]==['GET','POST','GET']
    calls.clear(); assert run(stock.set_balance(1,0,'TEST_STOCK',99))['verified']
    assert [c[0] for c in calls]==['GET','GET']


def test_prepare_no_duplicate_photos_cost_parent_sum_review(monkeypatch):
    p=product(); p['raw_description']=p['raw_description'].replace('ESTOQUE 155','ESTOQUE 156')
    monkeypatch.setattr(pipe,'content_for',AsyncMock(return_value={'short':'TEST','bullets':[],'complement':'TEST','mode':'source','category_id':None}))
    monkeypatch.setattr(pipe,'lookup_price',AsyncMock(return_value=SimpleNamespace(found=True,sale_price_int=8550)))
    curated=[{'link':f'https://orgbling.s3.amazonaws.com/{i}.jpg'} for i in range(12)]
    result=run(pipe.prepare(p,{'midia':{'imagens':{'internas':curated}}},True))
    assert result['photos']==12 and 'midia' not in result['payload'] and 'precoCusto' not in result['payload']
    assert result['variation_plan']['status']=='review'


def test_detach_preserves_existing_and_rechecks_own_photos(monkeypatch):
    entries=[{'axis':'Tamanho','value':'33','stock':9}]
    parent,patch,_=setup_apply(monkeypatch,entries)
    child={'id':2,'gtin':'12345670','gtinEmbalagem':'12345670','categoria':{'id':7},'dimensoes':{'altura':1,'largura':2,'profundidade':3},'variacao':{'produtoPai':{'cloneInfo':True}}}
    monkeypatch.setattr(pipe,'full_product',AsyncMock(side_effect=lambda pid:copy.deepcopy(parent if pid==1 else child)))
    monkeypatch.setattr(pipe,'missing_images',AsyncMock(side_effect=[[],product()['images']]))
    result=run(pipe.apply_product(product(),parent,prepared(entries)))
    body=patch.call_args_list[1].args[1]
    assert body['gtin']==child['gtin'] and body['categoria']==child['categoria'] and body['dimensoes']==child['dimensoes']
    assert body['variacao']['produtoPai']['cloneInfo'] is False
    assert patch.call_args_list[2].args[1]['midia']['imagens']['imagensURL']==[{'link':product()['images'][0]}]
    assert result['action']=='repaired'


def test_new_children_never_clear_image_arrays(monkeypatch):
    calls=[]
    def request(method,path,**kw):
        calls.append((method,path,kw.get('json',{})))
        if method=='PATCH': return response(data={'variations':{'saved':[{'id':2,'nomeVariacao':'Tamanho:33'}]}})
        return response(data={'id':1,'codigo':'TEST_PARENT'})
    monkeypatch.setattr(bv.bling_service,'bling_request',AsyncMock(side_effect=request))
    result=run(bv.create_variations(1,{'id':1,'codigo':'TEST_PARENT'},['33'],parent_images=product()['images'],apply_stock=False,clone_info=False))
    assert result['created']==1
    assert calls[0][2]['variacoes'][0]['variacao']['produtoPai']['cloneInfo'] is False
    assert all(body.get('midia',{}).get('imagens',{}).get('internas')!=[] for _,_,body in calls)


def test_false_200_image_not_fully_applied(monkeypatch):
    current={'id':1,'codigo':'TEST_PARENT','nome':'TEST_Sapato','marca':'Monseg'}
    monkeypatch.setattr(pipe,'full_product',AsyncMock(return_value=current))
    monkeypatch.setattr(pipe.bling_service,'bling_request',AsyncMock(return_value=response(data={})))
    monkeypatch.setattr(pipe,'missing_images',AsyncMock(return_value=product()['images']))
    monkeypatch.setattr(pipe,'resolve_deposit',AsyncMock(return_value=99))
    monkeypatch.setattr(pipe,'set_balance',AsyncMock(return_value={'verified':True}))
    prep=prepared(); prep['payload']['midia']={'imagens':{'imagensURL':[{'link':product()['images'][0]}]}}
    result=run(pipe.apply_product(product(),current,prep))
    assert result['action']=='partial' and any('Fotos' in i for i in result['issues'])


@pytest.mark.parametrize('wrong',[None,'cost','product','supplier','code','default'])
def test_supplier_cost_readback_contract(monkeypatch,wrong):
    link={'id':4,'produto':{'id':1},'fornecedor':{'id':99},'codigo':'2404','padrao':True,'precoCusto':37.65,'precoCompra':37.65}
    if wrong=='cost': link['precoCusto']=9.99
    if wrong=='product': link['produto']['id']=2
    if wrong=='supplier': link['fornecedor']['id']=88
    if wrong=='code': link['codigo']='OTHER'
    if wrong=='default': link['padrao']=False
    request=AsyncMock(side_effect=[response(data=[]),response(data={}),response(data=[link])])
    monkeypatch.setattr(pipe.bling_service,'bling_request',request)
    assert run(REAL_LINK(1,product(),99))==('created' if wrong is None else 'error:verification')
    assert request.call_args_list[1].args==('POST','/produtos/fornecedores')


def test_second_balance_failure_saves_first_checkpoint(safe,monkeypatch):
    entries=[{'axis':'Tamanho','value':'33','stock':9},{'axis':'Tamanho','value':'34','stock':10}]
    parent,_,_=setup_apply(monkeypatch,entries)
    p=product(); p['_run_id']='TEST_PROGRESS'
    safe.dropper_runs.docs.append({'id':'TEST_PROGRESS','items':[]})
    monkeypatch.setattr(pipe,'set_balance',AsyncMock(side_effect=[{'verified':True,'after':9},RuntimeError('TEST second unknown')]))
    with pytest.raises(RuntimeError,match='second unknown'): run(pipe.apply_product(p,parent,prepared(entries)))
    assert p['_progress']['stocks']==[{'verified':True,'after':9}]
    assert p['_progress']['stock_target']['product_id']==3
    assert safe.dropper_runs.docs[0]['current_progress']['stocks']==p['_progress']['stocks']


def test_all_skipped_apply_stock_false_no_rebalance(monkeypatch):
    rebalance=AsyncMock(); monkeypatch.setattr(bv,'rebalance_children_stock',rebalance)
    parent={'id':1,'codigo':'TEST_PARENT','formato':'V','variacoes':[{'id':2,'variacao':{'nome':'Tamanho:33'}}]}
    assert run(bv.create_variations(1,parent,['33'],apply_stock=False))['skipped']==1
    assert rebalance.await_count==0 and pipe.bling_service.bling_request.await_count==0


def test_real_readonly_source_photo_resize(monkeypatch):
    # Public GETs only; transformed Bling copy is MOCKED, never uploaded.
    load_dotenv('/app/frontend/.env',override=False)
    r=requests.get(os.environ['REACT_APP_BACKEND_URL'].rstrip('/')+'/api/dropper/products',params={'limit':100},timeout=30)
    assert r.status_code==200
    p=next(p for p in r.json() if p['sku']=='PRODDP2404')
    assert p['stock']==155 and len(p['images'])==6
    a=p['images'][0]; assert images.trusted_image_url(a)
    r=requests.get(a,timeout=30); assert r.status_code==200
    assert len(r.content)<12_000_000
    with Image.open(BytesIO(r.content)) as photo:
        photo=photo.convert('RGB'); photo.thumbnail((400,400))
        converted=encoded(photo,'JPEG',quality=85)
    b='https://orgbling.s3.amazonaws.com/TEST_RESIZED.jpg'
    mock_images(monkeypatch,{a:r.content,b:converted})
    fa=run(images.fingerprint(a)); fb=run(images.fingerprint(b))
    assert fa and fb
    print('Real-source resize distances:',fa[1]-fb[1],fa[2]-fb[2],fa[4]-fb[4],abs(fa[3]-fb[3]))
    assert run(images.missing_images([a],[b]))==[]


def test_new_inherited_gtin_stays_review_not_deleted(monkeypatch):
    entries=[{'axis':'Tamanho','value':'33','stock':9}]
    parent,patch,_=setup_apply(monkeypatch)
    parent['gtin']='2005400969580'
    created={**parent,'formato':'V','variacoes':[{'id':2,'codigo':'TEST_CHILD','variacao':{'nome':'Tamanho:33'}}]}
    parent_reads=[0]
    def full(pid):
        if pid==2: return {'id':2,'gtin':parent['gtin'],'variacao':{'produtoPai':{'cloneInfo':False}}}
        parent_reads[0]+=1
        return parent if parent_reads[0]==1 else created
    monkeypatch.setattr(pipe,'full_product',AsyncMock(side_effect=full))
    create=AsyncMock(return_value={'created':1}); monkeypatch.setattr(bv,'create_variations',create)
    result=run(pipe.apply_product(product(),parent,prepared(entries)))
    assert create.call_args.kwargs['clone_info'] is False
    assert result['action']=='partial' and result['variation_plan']['status']=='review'
    assert any('EAN' in issue for issue in result['issues'])
    assert all('gtin' not in call.args[1] for call in patch.call_args_list)


def test_child_snapshot_precedes_parent_inherited_field_change(safe,monkeypatch):
    # Simulate cloneInfo propagation: changing a parent also changes inherited child data.
    entries=[{'axis':'Tamanho','value':'33','stock':9}]
    parent,_,_=setup_apply(monkeypatch,entries)
    parent['gtin']='12345670'
    child={'id':2,'gtin':'12345670','variacao':{'produtoPai':{'cloneInfo':True}}}
    before_child=copy.deepcopy(child)
    writes=[]
    async def patch(pid,payload):
        writes.append((pid,copy.deepcopy(payload)))
        if pid==1:
            parent.update(payload)
            child['gtin']=payload['gtin']
        else: child.update(payload)
        return []
    monkeypatch.setattr(pipe,'full_product',AsyncMock(side_effect=lambda pid:copy.deepcopy(parent if pid==1 else child)))
    monkeypatch.setattr(pipe,'_patch',patch)
    prep=prepared(entries); prep['payload']['gtin']='2005400969580'
    run(pipe.apply_product(product(),parent,prep))
    snapshot=next(s for s in safe.dropper_before_changes.docs if s['product_id']==2)
    assert snapshot['before']['gtin']==before_child['gtin'], 'Child snapshot taken only AFTER inherited parent changes'
    assert writes[1][1]['gtin']==before_child['gtin'], 'Old child barcode was not preserved'