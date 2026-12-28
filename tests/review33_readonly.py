"""Read-only production checks: local historical counts/cache and safe public GET routes."""
import json
import sys
from pathlib import Path
from dotenv import dotenv_values
from pymongo import MongoClient
import requests

sys.path.insert(0, '/app/backend')
from variation_detector import analyze_variations
from robot_variations import build_variation_plan

config = dotenv_values('/app/backend/.env')
client = MongoClient(config['MONGO_URL'], serverSelectionTimeoutMS=10000)
db = client[config['DB_NAME']]
expected_counts = {'dropper_runs':17, 'dropper_products':26, 'dropper_captures':6,
                   'dropper_access':1, 'dropper_content':11, 'dropper_before_changes':95}
report = {'historical_counts': {}, 'products': {}, 'public_gets': {}}
for name, expected in expected_counts.items():
    count = db[name].count_documents({})
    report['historical_counts'][name] = {'actual':count, 'expected':expected, 'match':count == expected}
for sku in ['R36S', 'AL-8297', 'CELL-11068LR44', 'B125A-P18Sortido', 'KA-8705']:
    raw = db.product_raw.find_one({'sku':sku}, {'_id':0, 'raw_description':1, 'raw_title':1})
    description, title = (raw or {}).get('raw_description', ''), (raw or {}).get('raw_title', '')
    analysis = analyze_variations(description, title).model_dump()
    report['products'][sku] = {'raw_exists':bool(raw), 'description_length':len(description),
        'plan_status':build_variation_plan(description, title)['status'], 'analysis':analysis}
base = dotenv_values('/app/frontend/.env')['REACT_APP_BACKEND_URL'].rstrip('/')
for path in ['/api/', '/api/trimpro/status', '/api/dropper/status', '/api/dropper/products', '/api/dropper/source-cache']:
    response = requests.get(base + path, timeout=30)
    data = response.json()
    if path == '/api/trimpro/status':
        data = {k: data.get(k) for k in ['configured', 'authenticated', 'execution_enabled', 'message', 'checked_at']}
    report['public_gets'][path] = {'status':response.status_code, 'data':data}
client.close()
Path('/app/test_reports/review33_readonly.json').write_text(json.dumps(report, indent=2, ensure_ascii=False))
print(json.dumps(report, indent=2, ensure_ascii=False))