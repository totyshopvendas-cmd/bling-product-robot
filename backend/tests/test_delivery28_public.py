"""Real public read-only audit and snapshot export; no robot or Bling writes."""
import json
import os
from pathlib import Path
from io import BytesIO
import time
import zipfile
import xml.etree.ElementTree as ET
import requests
import pytest
from dotenv import load_dotenv
from openpyxl import load_workbook

load_dotenv('/app/frontend/.env')
BASE=os.environ['REACT_APP_BACKEND_URL'].rstrip('/')+'/api'
SKUS=['KA-329-5G','ZSS-011','CON-7434']
REPORTS=Path('/app/test_reports')

def get(path):
    response=requests.get(BASE+path,timeout=90)
    assert response.status_code==200,response.text[:400]
    return response

def test_public_destinations_history_dropper():
    choices=get('/product-exports/destinations').json()
    assert {p['id'] for p in choices['platforms']}=={'shopee','amazon','kwai','magalu'}
    assert choices['publication_supported'] is False and choices['stores']
    assert len({s['id'] for s in choices['stores']})==len(choices['stores'])
    assert isinstance(get('/product-exports/jobs').json(),list)
    products=get('/dropper/products?limit=3').json()
    assert isinstance(products,list)
    assert all('variation_plan' in p for p in products)
    assert isinstance(get('/dropper/status').json()['cached_products'],int)
    assert isinstance(get('/bling/enrichment/logs?limit=3').json(),list)

@pytest.mark.parametrize('marketplace',['shopee','amazon','magalu'])
def test_public_three_real_audit(marketplace):
    r=requests.post(BASE+'/export-audit/report',json={'skus':SKUS,'marketplace':marketplace},timeout=120)
    assert r.status_code==200,r.text[:400]
    report=r.json(); (REPORTS/f'audit28_{marketplace}.json').write_text(json.dumps(report,ensure_ascii=False))
    assert report['read_only'] is True and len(report['products'])==3
    assert report['complete_live_comparison'],[(p['sku'],p['error']) for p in report['products']]
    if marketplace!='magalu':
        expected={'KA-329-5G':'85444200','ZSS-011':'95051000','CON-7434':'95045000'}
        rownum=7
        for product in report['products']:
            for row in product['rows']:
                fields={f['field']:f for f in row['fields']}
                assert fields['NCM']['sheet_value']==expected[product['sku']]
                assert fields['SKU']['sheet_column'].endswith(str(rownum))
                rownum+=1

def test_public_invalid_audit_and_export_filters():
    for skus in (['TEST_A','TEST_A','TEST_B'],['TEST_A'],['TEST_A','TEST_B','TEST_C','TEST_D']):
        r=requests.post(BASE+'/export-audit/report',json={'skus':skus},timeout=30)
        assert r.status_code==422 and 'detail' in r.json()
    r=requests.post(BASE+'/product-exports/jobs',json={'destinations':['TEST_INVALID'],'skus':[SKUS[0]]},timeout=30)
    assert r.status_code==422 and 'detail' in r.json()
    r=requests.post(BASE+'/product-exports/jobs',json={'destinations':['kwai'],'source':'dropper','skus':['TEST_NO_MATCH']},timeout=30)
    assert r.status_code==422 and 'Nenhum SKU' in r.json()['detail']

def test_public_export_all_stores_files_immutable():
    r=requests.post(BASE+'/product-exports/jobs',json={'destinations':['shopee','amazon','kwai','magalu'],
                   'all_stores':True,'skus':SKUS,'limit':3},timeout=90)
    if r.status_code==409: pytest.skip('Another export active; no changes to foreign job')
    assert r.status_code==200,r.text[:400]
    job_id=r.json()['id']
    (REPORTS/'export28_created_job.json').write_text(json.dumps({'id':job_id}))
    try:
        for _ in range(90):
            job=get('/product-exports/jobs/'+job_id).json()
            if job['status'] not in ('running','pausing'): break
            time.sleep(2)
        assert job['status']=='completed',job
        assert job['skus']==SKUS and job['processed']==3 and job['publication']=='not_requested'
        assert len(job['destinations'])>=4+57
        (REPORTS/'export28_job.json').write_text(json.dumps(job,ensure_ascii=False))
        failures=[]
        for dest in [d['id'] for d in job['destinations']]+['pending']:
            first=get(f'/product-exports/jobs/{job_id}/files/{dest}')
            try:
                wb=load_workbook(BytesIO(first.content),data_only=True,keep_vba=dest=='amazon')
                assert wb.sheetnames
            except ValueError as exc:
                failures.append({'destination':dest,'error':str(exc)})
                # Continue checking all destinations; XML content remains independently inspectable.
                with zipfile.ZipFile(BytesIO(first.content)) as z:
                    for name in z.namelist():
                        if name.endswith('.xml'): ET.fromstring(z.read(name))
            if dest in ('shopee','amazon','kwai','magalu','pending'):
                ext='xlsm' if dest=='amazon' else 'xlsx'
                (REPORTS/f'export28_{dest}.{ext}').write_bytes(first.content)
                second=get(f'/product-exports/jobs/{job_id}/files/{dest}')
                with zipfile.ZipFile(BytesIO(first.content)) as a, zipfile.ZipFile(BytesIO(second.content)) as b:
                    changed=[n for n in a.namelist() if a.read(n)!=b.read(n)]
                    if changed: failures.append({'destination':dest,'changed_files':changed})
                    assert all(n=='docProps/core.xml' for n in changed),changed
        assert get(f'/product-exports/jobs/{job_id}').json()['items']==job['items']
        (REPORTS/'export28_file_failures.json').write_text(json.dumps(failures))
        assert not failures,failures
    finally:
        # Cleanup ONLY internal records created by this test, never products or seeded data.
        from pymongo import MongoClient
        load_dotenv('/app/backend/.env')
        client=MongoClient(os.environ['MONGO_URL'])
        db=client[os.environ['DB_NAME']]
        state=db.product_export_jobs.find_one({'id':job_id})
        if state and state['status'] not in ('running','pausing'):
            db.product_export_snapshots.delete_many({'job_id':job_id})
            db.product_export_jobs.delete_one({'id':job_id})
        client.close()