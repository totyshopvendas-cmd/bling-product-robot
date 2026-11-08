"""Persist capture provenance; cached products remain history, never a fallback."""
import uuid
from datetime import datetime, timezone
from db import db


async def latest_capture():
    return await db.dropper_captures.find_one({}, {'_id': 0}, sort=[('started_at', -1)])


async def capture_and_save(limit, scrape, save):
    run_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    await db.dropper_captures.update_one({'id': run_id}, {'$set': {
        'status': 'reading', 'started_at': now, 'updated_at': now, 'skus': [], 'saved': 0,
    }}, upsert=True)
    try:
        products = await scrape(limit)
        if not products:
            raise RuntimeError('Nenhum produto retornou nesta captura. O histórico foi preservado, sem cadastro automático.')
        for product in products:
            product['capture_run_id'] = run_id
            product['captured_at'] = now
        saved = await save(products)
        if saved != len(products):
            raise RuntimeError('Captura incompleta; cadastro automático bloqueado e histórico preservado.')
        await db.dropper_captures.update_one({'id': run_id}, {'$set': {
            'status': 'completed', 'saved': saved, 'skus': [p['sku'] for p in products],
            'updated_at': datetime.now(timezone.utc).isoformat(),
        }})
        return {'ok': bool(saved), 'saved': saved, 'products': products, 'capture_run_id': run_id}
    except Exception as exc:
        await db.dropper_captures.update_one({'id': run_id}, {'$set': {
            'status': 'failed', 'message': str(exc)[:220], 'updated_at': datetime.now(timezone.utc).isoformat(),
        }})
        raise


async def select_source_skus(skus=None, repair_only=False):
    if skus or repair_only:
        return skus  # Explicit repairs still MUST freshly read every selected URL.
    capture = await latest_capture()
    if not capture or capture.get('status') != 'completed' or not capture.get('skus'):
        raise RuntimeError('Capture os produtos com sucesso antes de cadastrar. Produtos do histórico não serão usados automaticamente.')
    return capture['skus']