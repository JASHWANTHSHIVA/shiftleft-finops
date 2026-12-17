import statistics
from datetime import date
from pathlib import Path

import duckdb
from pydantic import BaseModel, Field

REQUIRED_FOCUS_COLUMNS: frozenset[str] = frozenset(
    {
        "BilledCost",
        "EffectiveCost",
        "ChargeCategory",
        "ServiceName",
        "ChargePeriodStart",
        "ConsumedQuantity",
        "ConsumedUnit",
    }
)


class ServiceCost(BaseModel):
    service_name: str
    effective_cost: float


class AITokenMetrics(BaseModel):
    input_tokens: float = 0.0
    cached_read_tokens: float = 0.0
    output_tokens: float = 0.0
    ai_effective_cost: float = 0.0
    prompt_cache_hit_rate: float = 0.0
    input_to_output_ratio: float = 0.0


class SpendAnomaly(BaseModel):
    usage_date: date
    effective_cost: float
    baseline_mean: float
    z_score: float


class FocusSummary(BaseModel):
    row_count: int
    billed_cost: float
    effective_cost: float
    cost_variance: float
    principal_attribution_pct: float
    top_services: list[ServiceCost] = Field(default_factory=list)
    ai_metrics: AITokenMetrics = Field(default_factory=AITokenMetrics)
    anomalies: list[SpendAnomaly] = Field(default_factory=list)


class FocusDuckDBEngine:
    def __init__(self, memory_limit: str = "256MB", threads: int = 2) -> None:
        self._config: dict[str, str | bool | int | float | list[str]] = {
            "memory_limit": memory_limit,
            "threads": str(threads),
        }

    def analyze_parquet(
        self,
        parquet_path: Path,
        z_threshold: float = 2.5,
        min_baseline_days: int = 3,
    ) -> FocusSummary:
        if not parquet_path.exists():
            raise FileNotFoundError(f"FOCUS Parquet file not found: {parquet_path}")

        with duckdb.connect(":memory:", config=self._config) as con:
            rel = con.read_parquet(str(parquet_path))
            columns = set(rel.columns)
            missing = REQUIRED_FOCUS_COLUMNS - columns
            if missing:
                raise ValueError(f"Missing required FOCUS columns: {sorted(missing)}")

            rel.create_view("focus_raw", replace=True)

            totals = con.execute(
                """
                SELECT
                    COUNT(*)::BIGINT,
                    COALESCE(SUM(BilledCost), 0.0),
                    COALESCE(SUM(EffectiveCost), 0.0)
                FROM focus_raw
                """
            ).fetchone()
            if totals is None:
                raise RuntimeError("Failed to compute FOCUS aggregate totals")

            row_count = int(totals[0])
            billed_cost = float(totals[1])
            effective_cost = float(totals[2])

            attribution_pct = self._compute_attribution_pct(con, columns, effective_cost)
            top_services = self._compute_top_services(con)
            ai_metrics = self._compute_ai_metrics(con, columns)
            daily_rows = con.execute(
                """
                SELECT
                    CAST(ChargePeriodStart AS DATE) AS usage_date,
                    COALESCE(SUM(EffectiveCost), 0.0) AS daily_cost
                FROM focus_raw
                GROUP BY 1
                ORDER BY 1
                """
            ).fetchall()

        anomalies = self._detect_anomalies(
            [(row[0], float(row[1])) for row in daily_rows],
            z_threshold=z_threshold,
            min_baseline_days=min_baseline_days,
        )

        return FocusSummary(
            row_count=row_count,
            billed_cost=round(billed_cost, 6),
            effective_cost=round(effective_cost, 6),
            cost_variance=round(billed_cost - effective_cost, 6),
            principal_attribution_pct=round(attribution_pct, 2),
            top_services=top_services,
            ai_metrics=ai_metrics,
            anomalies=anomalies,
        )

    def _compute_attribution_pct(
        self,
        con: duckdb.DuckDBPyConnection,
        columns: set[str],
        total_effective_cost: float,
    ) -> float:
        if "PrincipalId" not in columns or total_effective_cost <= 0:
            return 0.0
        row = con.execute(
            """
            SELECT COALESCE(
                SUM(
                    CASE
                        WHEN PrincipalId IS NOT NULL
                         AND TRIM(CAST(PrincipalId AS VARCHAR)) <> ''
                        THEN EffectiveCost ELSE 0
                    END
                ),
                0.0
            )
            FROM focus_raw
            """
        ).fetchone()
        attributed = float(row[0]) if row is not None else 0.0
        return (attributed / total_effective_cost) * 100.0

    def _compute_top_services(
        self,
        con: duckdb.DuckDBPyConnection,
        limit: int = 5,
    ) -> list[ServiceCost]:
        rows = con.execute(
            """
            SELECT
                ServiceName,
                COALESCE(SUM(EffectiveCost), 0.0) AS service_cost
            FROM focus_raw
            GROUP BY 1
            ORDER BY 2 DESC
            LIMIT ?
            """,
            [limit],
        ).fetchall()
        return [
            ServiceCost(service_name=str(row[0]), effective_cost=round(float(row[1]), 6))
            for row in rows
        ]

    def _compute_ai_metrics(
        self,
        con: duckdb.DuckDBPyConnection,
        columns: set[str],
    ) -> AITokenMetrics:
        if "SkuPriceDetails" not in columns:
            return AITokenMetrics()

        row = con.execute(
            """
            SELECT
                COALESCE(SUM(
                    CASE
                        WHEN json_extract_string(SkuPriceDetails, '$.TokenDirection') = 'Input'
                        THEN ConsumedQuantity ELSE 0
                    END
                ), 0.0),
                COALESCE(SUM(
                    CASE
                        WHEN json_extract_string(SkuPriceDetails, '$.TokenDirection') = 'Input'
                         AND json_extract_string(SkuPriceDetails, '$.TokenCacheAction') = 'Read'
                        THEN ConsumedQuantity ELSE 0
                    END
                ), 0.0),
                COALESCE(SUM(
                    CASE
                        WHEN json_extract_string(SkuPriceDetails, '$.TokenDirection') = 'Output'
                        THEN ConsumedQuantity ELSE 0
                    END
                ), 0.0),
                COALESCE(SUM(
                    CASE
                        WHEN json_extract_string(SkuPriceDetails, '$.ModelId') IS NOT NULL
                        THEN EffectiveCost ELSE 0
                    END
                ), 0.0)
            FROM focus_raw
            """
        ).fetchone()
        if row is None:
            return AITokenMetrics()

        input_tokens = float(row[0])
        cached_read = float(row[1])
        output_tokens = float(row[2])
        ai_cost = float(row[3])

        hit_rate = (cached_read / input_tokens) if input_tokens > 0 else 0.0
        io_ratio = (input_tokens / output_tokens) if output_tokens > 0 else 0.0
        return AITokenMetrics(
            input_tokens=input_tokens,
            cached_read_tokens=cached_read,
            output_tokens=output_tokens,
            ai_effective_cost=round(ai_cost, 6),
            prompt_cache_hit_rate=round(hit_rate, 4),
            input_to_output_ratio=round(io_ratio, 4),
        )

    def _detect_anomalies(
        self,
        daily_rows: list[tuple[date, float]],
        z_threshold: float,
        min_baseline_days: int,
    ) -> list[SpendAnomaly]:
        anomalies: list[SpendAnomaly] = []
        for idx in range(min_baseline_days, len(daily_rows)):
            usage_day, actual_cost = daily_rows[idx]
            baseline = [cost for _, cost in daily_rows[:idx]]
            baseline_mean = statistics.mean(baseline)
            baseline_std = statistics.pstdev(baseline)
            if baseline_std == 0:
                z_score = 999.0 if actual_cost > baseline_mean else 0.0
            else:
                z_score = (actual_cost - baseline_mean) / baseline_std

            if z_score >= z_threshold:
                anomalies.append(
                    SpendAnomaly(
                        usage_date=usage_day,
                        effective_cost=round(actual_cost, 6),
                        baseline_mean=round(baseline_mean, 6),
                        z_score=round(z_score, 2),
                    )
                )
        return anomalies
