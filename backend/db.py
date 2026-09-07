"""MongoDB connection and shared client."""
import os
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from dotenv import load_dotenv
from pathlib import Path

load_dotenv(Path(__file__).parent / '.env')

mongo_url: str = os.environ['MONGO_URL']
client: AsyncIOMotorClient = AsyncIOMotorClient(mongo_url)
db: AsyncIOMotorDatabase = client[os.environ['DB_NAME']]


async def init_indexes() -> None:
    """Create required MongoDB indexes (idempotent)."""
    await db.bling_tokens.create_index("account_id", unique=True)
    await db.pricing.create_index("cost_cents", unique=True)
    await db.robot_logs.create_index([("created_at", -1)])
    await db.products_cache.create_index("johndrop_id", unique=True)
    await db.settings.create_index("key", unique=True)
    await db.integration_credentials.create_index("provider", unique=True)
    await db.shopee_categories.create_index([("shop_id", 1), ("category_id", 1)], unique=True)
    await db.shopee_attribute_rules.create_index([("shop_id", 1), ("category_id", 1)], unique=True)
    await db.shopee_category_mappings.create_index("bling_category_id", unique=True)
    await db.shopee_validation_reports.create_index("product_id", unique=True)
    await db.shopee_category_sync_runs.create_index([("started_at", -1)])
    await db.shopee_validation_runs.create_index([("started_at", -1)])
    await db.notifications.create_index([("read", 1), ("created_at", -1)])
    await db.bulk_jobs.create_index([("state", 1), ("started_at", -1)])
