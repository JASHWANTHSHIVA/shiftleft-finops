from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx2
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

AZURE_RETAIL_PRICES_URL = "https://prices.azure.com/api/retail/prices"
HOURS_PER_MONTH = 730.0


class PriceLookupError(LookupError):
    pass


class PriceQuote(BaseModel):
    service_name: str
    arm_region_name: str
    arm_sku_name: str
    unit_price: float
    unit_of_measure: str
    currency_code: str = "USD"
    meter_name: str = ""
    source: Literal["cache", "azure_api", "fallback"]

    def monthly_estimate(self, hours_per_month: float = HOURS_PER_MONTH) -> float:
        unit = self.unit_of_measure.lower()
        if "hour" in unit:
            return round(self.unit_price * hours_per_month, 2)
        return round(self.unit_price, 2)


def _escape_odata(value: str) -> str:
    return value.replace("'", "''")


class AzurePricingClient:
    def __init__(
        self,
        db: AsyncDatabase[dict[str, Any]] | None = None,
        http_client: httpx2.AsyncClient | None = None,
        cache_ttl_seconds: int = 86_400,
        collection_name: str = "azure_price_cache",
    ) -> None:
        self._db = db
        self._http_client = http_client
        self._cache_ttl_seconds = cache_ttl_seconds
        self._collection_name = collection_name

    async def ensure_indexes(self) -> None:
        if self._db is None:
            return
        await self._db[self._collection_name].create_index(
            "cached_at",
            expireAfterSeconds=self._cache_ttl_seconds,
        )

    async def get_price(
        self,
        service_name: str,
        arm_region_name: str,
        arm_sku_name: str,
        currency_code: str = "USD",
    ) -> PriceQuote:
        region = arm_region_name.strip().lower().replace(" ", "")
        currency = currency_code.strip().upper()
        cache_key = f"{service_name}|{region}|{arm_sku_name}|{currency}"

        cached = await self._read_cache(cache_key)
        if cached is not None:
            return cached

        items = await self._fetch_retail_items(
            service_name=service_name,
            arm_region_name=region,
            arm_sku_name=arm_sku_name,
            currency_code=currency,
        )
        selected = self._select_standard_meter(items)
        if selected is None:
            raise PriceLookupError(
                f"No standard consumption price found for {service_name} {arm_sku_name} in {region}"
            )

        quote = PriceQuote(
            service_name=service_name,
            arm_region_name=region,
            arm_sku_name=arm_sku_name,
            unit_price=float(selected["retailPrice"]),
            unit_of_measure=str(selected.get("unitOfMeasure", "1 Hour")),
            currency_code=currency,
            meter_name=str(selected.get("meterName", "")),
            source="azure_api",
        )
        await self._write_cache(cache_key, quote)
        return quote

    async def _read_cache(self, cache_key: str) -> PriceQuote | None:
        if self._db is None:
            return None
        doc = await self._db[self._collection_name].find_one({"_id": cache_key})
        if doc is None:
            return None

        cached_at = doc.get("cached_at")
        if isinstance(cached_at, datetime):
            aware_cached_at = cached_at if cached_at.tzinfo else cached_at.replace(tzinfo=UTC)
            if datetime.now(UTC) - aware_cached_at > timedelta(seconds=self._cache_ttl_seconds):
                return None

        return PriceQuote(
            service_name=str(doc["service_name"]),
            arm_region_name=str(doc["arm_region_name"]),
            arm_sku_name=str(doc["arm_sku_name"]),
            unit_price=float(doc["unit_price"]),
            unit_of_measure=str(doc["unit_of_measure"]),
            currency_code=str(doc.get("currency_code", "USD")),
            meter_name=str(doc.get("meter_name", "")),
            source="cache",
        )

    async def _write_cache(self, cache_key: str, quote: PriceQuote) -> None:
        if self._db is None:
            return
        doc: dict[str, Any] = {
            "service_name": quote.service_name,
            "arm_region_name": quote.arm_region_name,
            "arm_sku_name": quote.arm_sku_name,
            "unit_price": quote.unit_price,
            "unit_of_measure": quote.unit_of_measure,
            "currency_code": quote.currency_code,
            "meter_name": quote.meter_name,
            "cached_at": datetime.now(UTC),
        }
        await self._db[self._collection_name].update_one(
            {"_id": cache_key},
            {"$set": doc},
            upsert=True,
        )

    async def _fetch_retail_items(
        self,
        service_name: str,
        arm_region_name: str,
        arm_sku_name: str,
        currency_code: str,
    ) -> list[dict[str, Any]]:
        odata_filter = (
            f"serviceName eq '{_escape_odata(service_name)}' "
            f"and armRegionName eq '{_escape_odata(arm_region_name)}' "
            f"and armSkuName eq '{_escape_odata(arm_sku_name)}' "
            "and priceType eq 'Consumption'"
        )
        params = {
            "currencyCode": currency_code,
            "$filter": odata_filter,
        }

        if self._http_client is not None:
            response = await self._http_client.get(AZURE_RETAIL_PRICES_URL, params=params)
            response.raise_for_status()
            payload: dict[str, Any] = response.json()
            return list(payload.get("Items", []))

        async with httpx2.AsyncClient(timeout=httpx2.Timeout(15.0)) as client:
            response = await client.get(AZURE_RETAIL_PRICES_URL, params=params)
            response.raise_for_status()
            payload = response.json()
            return list(payload.get("Items", []))

    def _select_standard_meter(self, items: list[dict[str, Any]]) -> dict[str, Any] | None:
        candidates: list[dict[str, Any]] = []
        for item in items:
            price = float(item.get("retailPrice", 0.0))
            if price <= 0:
                continue
            meter = str(item.get("meterName", "")).lower()
            sku = str(item.get("skuName", "")).lower()
            product = str(item.get("productName", "")).lower()
            if "spot" in meter or "low priority" in meter:
                continue
            if "spot" in sku or "low priority" in sku:
                continue
            if "windows" in product:
                continue
            candidates.append(item)

        if not candidates:
            return None
        return min(candidates, key=lambda item: float(item["retailPrice"]))
