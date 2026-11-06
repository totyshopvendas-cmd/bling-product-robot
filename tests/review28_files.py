"""Inspect saved real exports/audits and clean ONLY the browser-created job."""
import json
import os
from pathlib import Path
from io import BytesIO
import xml.etree.ElementTree as ET
import zipfile
from dotenv import load_dotenv
from pymongo import MongoClient
from openpyxl import load_workbook

ROOT=Path('/app/test_reports')
ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}

def cells_from_zip(path):
    with zipfile.ZipFile(path) as z:
        xml=ET.fromstring(z.read('xl/worksheets/sheet2.xml'))
        return {c.attrib['r']: (''.join(c.itertext()) if c.get('t')=='inlineStr' else
                 c.find('s:v',ns).text if c.find('s:v',ns) is not None else None)
                for c in xml.findall('.//s:sheetData/s:row/s:c',ns)}

shopee=cells_from_zip(ROOT/'export28_shopee.xlsx')
amazon=load_workbook(ROOT/'export28_amazon.xlsm',keep_vba=True,data_only=True)
checks=0
for platform in ('shopee','amazon'):
    report=json.loads((ROOT/f'audit28_{platform}.json').read_text())
    for product in report['products']:
        for row in product['rows']:
            for field in row['fields']:
                if not field['sheet_column']: continue
                _,address=field['sheet_column'].split('!')
                actual=shopee.get(address) if platform=='shopee' else amazon['Modelo'][address].value
                expected=field['sheet_value']
                same=(actual in (None,'') and expected in (None,'')) or str(actual)==str(expected)
                if not same:
                    try: same=float(actual)==float(expected)
                    except (TypeError,ValueError): pass
                assert same,(platform,product['sku'],address,actual,expected)
                checks+=1
print('PASS real audit cells versus multi-SKU saved files:',checks)
import sys
sys.path.insert(0,'/app/backend')
from export_profiles import snapshot_workbook
rows=[{'SKU':f'TEST_{i}'} for i in range(61)]
content,_=snapshot_workbook('shopee',rows)
with zipfile.ZipFile(BytesIO(content)) as z:
    xml=ET.fromstring(z.read('xl/worksheets/sheet2.xml'))
    data=[r for r in xml.findall('.//s:sheetData/s:row',ns) if int(r.attrib['r'])>=7]
    assert len(data)==61
    print('PASS Shopee XML contains all 61 rows (normal openpyxl still FAILS)')
with zipfile.ZipFile('/app/backend/templates/shopee_template.xlsx') as z:
    for name in z.namelist():
        if name.startswith('xl/worksheets/') and name.endswith('.xml'):
            xml=ET.fromstring(z.read(name))
            for pane in xml.findall('.//s:pane',ns): print('Shopee template pane',name,pane.attrib)
print('File failures', (ROOT/'export28_file_failures.json').read_text())
wb=load_workbook(ROOT/'export28_magalu.xlsx',data_only=True)
print('Magalu actual sheets',wb.sheetnames)
report=json.loads((ROOT/'audit28_magalu.json').read_text())
print('Magalu audit labels',[(f['field'],f['sheet_column']) for f in report['products'][0]['rows'][0]['fields'] if f['field'] in ('SKU','Estoque','Preço')])
load_dotenv('/app/backend/.env')
client=MongoClient(os.environ['MONGO_URL']); db=client[os.environ['DB_NAME']]
metadata=ROOT/'ui28_created_job.json'
if metadata.exists():
    job_id=json.loads(metadata.read_text())['id']
    state=db.product_export_jobs.find_one({'id':job_id})
    if state and state['status'] not in ('running','pausing'):
        a=db.product_export_snapshots.delete_many({'job_id':job_id})
        b=db.product_export_jobs.delete_one({'id':job_id})
        print('Cleaned browser-created records',a.deleted_count,b.deleted_count)
client.close()