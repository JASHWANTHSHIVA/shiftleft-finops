from typing import Any

import httpx2
import pytest
from pymongo import AsyncMongoClient

from apps.api.core.config import get_settings
from apps.api.engines.azure_pricing import AzurePricingClient, PriceLookupError


async def test_azure_pricing_filters_spot_and_caches_in_mongodb() -> None:
    call_count = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal call_count
        call_count += 1
        assert "Standard_D4s_v5" in str(request.url)
        return httpx2.Response(
            200,
            request=request,
            json={
                "Items": [
                    {
                        "retailPrice": 0.04,
                        "unitOfMeasure": "1 Hour",
                        "meterName": "D4s v5 Spot",
                        "skuName": "D4s v5 Spot",
                        "productName": "Virtual Machines Dv5 Series",
                    },
                    {
                        "retailPrice": 0.38,
                        "unitOfMeasure": "1 Hour",
                        "meterName": "D4s v5",
                        "skuName": "D4s v5",
                        "productName": "Virtual Machines Dv5 Series Windows",
                    },
                    {
                        "retailPrice": 0.192,
                        "unitOfMeasure": "1 Hour",
                        "meterName": "D4s v5",
                        "skuName": "D4s v5",
                        "productName": "Virtual Machines Dv5 Series",
                    },
                ]
            },
        )

    settings = get_settings()
    collection_name = "test_azure_price_cache"
    mongo_client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(settings.mongo_uri)
    db = mongo_client["shiftleft_finops"]

    try:
        await db[collection_name].drop()
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http_client:
            pricing = AzurePricingClient(
                db=db,
                http_client=http_client,
                cache_ttl_seconds=86_400,
                collection_name=collection_name,
            )
            await pricing.ensure_indexes()

            first = await pricing.get_price("Virtual Machines", "East US", "Standard_D4s_v5")
            second = await pricing.get_price("Virtual Machines", "eastus", "Standard_D4s_v5")

            indexes = await db[collection_name].index_information()

        assert call_count == 1
        assert first.source == "azure_api"
        assert first.unit_price == pytest.approx(0.192)
        assert first.monthly_estimate() == pytest.approx(140.16)
        assert second.source == "cache"
        assert second.unit_price == pytest.approx(0.192)
        assert indexes["cached_at_1"]["expireAfterSeconds"] == 86_400
    finally:
        await db[collection_name].drop()
        await mongo_client.close()


async def test_azure_pricing_raises_when_no_standard_meter_found() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, request=request, json={"Items": []})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http_client:
        pricing = AzurePricingClient(http_client=http_client)
        with pytest.raises(PriceLookupError, match="Standard_UNKNOWN"):
            await pricing.get_price("Virtual Machines", "eastus", "Standard_UNKNOWN")
