import json
from pathlib import Path

import duckdb
import pytest

from apps.api.engines.focus_duckdb import FocusDuckDBEngine


def _write_focus_1_5_parquet(path: Path) -> None:
    uncached_in = json.dumps(
        {
            "ModelDeveloper": "OpenAI",
            "ModelId": "gpt-4.1-nano",
            "TokenDirection": "Input",
            "TokenCacheAction": "Uncached",
        }
    )
    cached_in = json.dumps(
        {
            "ModelDeveloper": "OpenAI",
            "ModelId": "gpt-4.1-nano",
            "TokenDirection": "Input",
            "TokenCacheAction": "Read",
        }
    )
    output_tok = json.dumps(
        {
            "ModelDeveloper": "OpenAI",
            "ModelId": "gpt-4.1-nano",
            "TokenDirection": "Output",
            "TokenCacheAction": "Uncached",
        }
    )

    rows = [
        (10.0, 10.0, "Usage", "Container Apps", "2026-12-01 00:00:00", 1.0, "Hours", None, "api"),
        (11.0, 11.0, "Usage", "Container Apps", "2026-12-02 00:00:00", 1.0, "Hours", None, "api"),
        (9.5, 9.5, "Usage", "Container Apps", "2026-12-03 00:00:00", 1.0, "Hours", None, "api"),
        (10.5, 10.5, "Usage", "Container Apps", "2026-12-04 00:00:00", 1.0, "Hours", None, ""),
        (55.0, 50.0, "Usage", "Container Apps", "2026-12-05 00:00:00", 5.0, "Hours", None, "api"),
        (
            0.08,
            0.08,
            "Usage",
            "Azure OpenAI",
            "2026-12-05 01:00:00",
            800_000.0,
            "Tokens",
            uncached_in,
            "agent",
        ),
        (
            0.005,
            0.005,
            "Usage",
            "Azure OpenAI",
            "2026-12-05 01:00:00",
            200_000.0,
            "Tokens",
            cached_in,
            "agent",
        ),
        (
            0.10,
            0.10,
            "Usage",
            "Azure OpenAI",
            "2026-12-05 01:00:00",
            250_000.0,
            "Tokens",
            output_tok,
            "agent",
        ),
    ]

    with duckdb.connect(":memory:") as con:
        con.execute(
            """
            CREATE TABLE sample (
                BilledCost DOUBLE,
                EffectiveCost DOUBLE,
                ChargeCategory VARCHAR,
                ServiceName VARCHAR,
                ChargePeriodStart TIMESTAMP,
                ConsumedQuantity DOUBLE,
                ConsumedUnit VARCHAR,
                SkuPriceDetails VARCHAR,
                PrincipalId VARCHAR
            )
            """
        )
        con.executemany("INSERT INTO sample VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        con.execute(f"COPY sample TO '{path.as_posix()}' (FORMAT PARQUET)")


def test_focus_1_5_analytics_and_anomaly_detection(tmp_path: Path) -> None:
    parquet_file = tmp_path / "focus_1_5.parquet"
    _write_focus_1_5_parquet(parquet_file)

    summary = FocusDuckDBEngine().analyze_parquet(parquet_file)

    assert summary.row_count == 8
    assert summary.billed_cost == pytest.approx(96.185)
    assert summary.effective_cost == pytest.approx(91.185)
    assert summary.cost_variance == pytest.approx(5.0)
    assert summary.principal_attribution_pct == pytest.approx(88.49, abs=0.01)
    assert summary.top_services[0].service_name == "Container Apps"
    assert summary.top_services[1].service_name == "Azure OpenAI"

    assert summary.ai_metrics.input_tokens == 1_000_000.0
    assert summary.ai_metrics.cached_read_tokens == 200_000.0
    assert summary.ai_metrics.output_tokens == 250_000.0
    assert summary.ai_metrics.prompt_cache_hit_rate == 0.2
    assert summary.ai_metrics.input_to_output_ratio == 4.0
    assert summary.ai_metrics.ai_effective_cost == pytest.approx(0.185)

    assert len(summary.anomalies) == 1
    assert summary.anomalies[0].usage_date.isoformat() == "2026-12-05"
    assert summary.anomalies[0].z_score > 50.0


def test_focus_1_4_backward_compatibility(tmp_path: Path) -> None:
    parquet_file = tmp_path / "focus_1_4.parquet"
    with duckdb.connect(":memory:") as con:
        con.execute(
            """
            CREATE TABLE legacy_focus (
                BilledCost DOUBLE,
                EffectiveCost DOUBLE,
                ChargeCategory VARCHAR,
                ServiceName VARCHAR,
                ChargePeriodStart TIMESTAMP,
                ConsumedQuantity DOUBLE,
                ConsumedUnit VARCHAR
            )
            """
        )
        con.execute(
            """
            INSERT INTO legacy_focus VALUES
            (25.0, 20.0, 'Usage', 'Azure Storage', '2026-12-01 00:00:00', 100.0, 'GB')
            """
        )
        con.execute(f"COPY legacy_focus TO '{parquet_file.as_posix()}' (FORMAT PARQUET)")

    summary = FocusDuckDBEngine().analyze_parquet(parquet_file)

    assert summary.row_count == 1
    assert summary.cost_variance == pytest.approx(5.0)
    assert summary.principal_attribution_pct == 0.0
    assert summary.ai_metrics.input_tokens == 0.0
    assert summary.anomalies == []


def test_missing_required_focus_columns_raises(tmp_path: Path) -> None:
    bad_file = tmp_path / "invalid.parquet"
    with duckdb.connect(":memory:") as con:
        con.execute(f"COPY (SELECT 1 AS BilledCost) TO '{bad_file.as_posix()}' (FORMAT PARQUET)")

    with pytest.raises(ValueError, match="Missing required FOCUS columns"):
        FocusDuckDBEngine().analyze_parquet(bad_file)
