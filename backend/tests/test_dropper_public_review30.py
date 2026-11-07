"""Public Dropper validation and ONE read-only preview; never real Bling writes or AI."""
import json
import os
import time
from pathlib import Path
import pytest
import requests
from dotenv import load_dotenv

load_dotenv('/app/frontend/.env', override=False)
BASE_URL=os.environ['REACT_APP_BACKEND_URL'].rstrip('/')
EVIDENCE=Path('/app/test_reports/dropper30_public.json')
evidence={}


def test_readonly_status():
    r=requests.get(BASE_URL+'/api/dropper/status',timeout=60)
    assert r.status_code==200
    s=r.json(); evidence['before_state']={k:s.get(k) for k in ('state','message','last_action','processed','failed')}
    assert s['state'] in ('running','idle','error') and isinstance(s['cached_products'],int)


def test_readonly_proddp2404_cache():
    r=requests.get(BASE_URL+'/api/dropper/products',params={'limit':100},timeout=60)
    assert r.status_code==200
    p=next(x for x in r.json() if x['sku']=='PRODDP2404')
    evidence['cache']={k:p.get(k) for k in ('sku','cost','stock','images','facts','variation_plan','source_url','updated_at')}
    assert len(p['images'])==6 and len(p['facts']['children'])==11
    assert p['facts']['brand']=='Monseg' and p['facts']['ncm']=='6404.11.00'
    assert p['facts']['gtin']=='2005400969580'
    assert p['variation_plan']['status']=='ready'
    assert sum(e['stock'] for e in p['variation_plan']['entries'])==p['facts']['stock']


def test_invalid_requests_never_started():
    for payload in ({'skus':['BAD'],'dry_run':True},{'skus':['PRODDP2404']*21,'dry_run':True},{'max_products':21,'dry_run':True}):
        r=requests.post(BASE_URL+'/api/dropper/import/start',json=payload,timeout=60)
        assert r.status_code==422 and 'detail' in r.json()


def test_single_fresh_readonly_preview():
    s=requests.get(BASE_URL+'/api/dropper/status',timeout=60).json()
    if s['state']=='running': pytest.skip('Another job active; not interrupted')
    r=requests.post(BASE_URL+'/api/dropper/import/start',json={'skus':['PRODDP2404'],'max_products':1,'repair_only':True,'dry_run':True},timeout=60)
    assert r.status_code==200 and r.json()['dry_run'] is True
    deadline=time.monotonic()+160
    while time.monotonic()<deadline:
        time.sleep(2)
        s=requests.get(BASE_URL+'/api/dropper/status',timeout=60).json()
        if s['state']!='running': break
    evidence['after_state']={k:s.get(k) for k in ('state','message','last_action','processed','success','failed','last_preview')}
    EVIDENCE.write_text(json.dumps(evidence,ensure_ascii=False,indent=2))
    assert s['state']!='running','Read-only preview did not finish within160s'
    assert s['state']!='error',s.get('message')
    item=next((i for i in s['last_preview'] if i['sku']=='PRODDP2404'),None)
    assert item and item['action']=='would_repair',item
    assert item['photos']>=6 and len(item['variation_plan']['entries'])==11
    assert item['stock']==sum(e['stock'] for e in item['variation_plan']['entries'])
    assert item['content_mode']=='source'


def test_readonly_dropper_login_logs():
    r=requests.get(BASE_URL+'/api/robot/logs',params={'limit':200},timeout=60)
    assert r.status_code==200 and isinstance(r.json(),list)
    logs=[{k:row.get(k) for k in ('created_at','level','message')} for row in r.json() if 'Dropper' in str(row.get('message',''))]
    saved=json.loads(EVIDENCE.read_text()) if EVIDENCE.exists() else {}
    saved['dropper_logs']=logs
    EVIDENCE.write_text(json.dumps(saved,ensure_ascii=False,indent=2))
    print('Dropper logs: total',len(logs),'failed-login',sum('login falhou' in x['message'] for x in logs),'login-OK',sum('login OK' in x['message'] for x in logs))