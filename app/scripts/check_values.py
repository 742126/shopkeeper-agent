"""Check the actual ES index built from the supplied demo data."""

import asyncio

from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import MODE
from app.repositories.es.value_es_repository import ValueESRepository


async def check():
    if MODE != "services":
        raise RuntimeError(
            "Enable SHOP_MODE=services and run build_meta_knowledge first"
        )
    es_client_manager.init()
    try:
        repo = ValueESRepository(es_client_manager.client)
        response = await es_client_manager.client.get(repo.path + "/_count")
        response.raise_for_status()
        count = response.json()["count"]
        if count != 74:
            raise RuntimeError(
                f"Expected 74 sample values in a clean index, found {count}"
            )
        hits = await repo.search("华东")
        if (
            not hits
            or hits[0].column_id != "dim_region.region_name"
            or hits[0].value != "华东"
        ):
            raise RuntimeError("Expected the exact region at rank 1")
        print("PASS: 74 values, top hit dim_region.region_name = 华东")
    finally:
        await es_client_manager.close()


if __name__ == "__main__":
    asyncio.run(check())
