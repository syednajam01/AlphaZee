"""Phase H3 verification: reproducible capacity/export/cleanup baseline harness and URL safety guard."""

from __future__ import annotations

import pytest

from scripts.measure_capacity_baseline import run_capacity_baseline, validate_benchmark_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "postgresql://alphazee:pw@localhost:5433/alphazee_dev",
        "postgresql://alphazee:pw@remote.example:5433/alphazee_test",
        "postgresql://alphazee:pw@127.0.0.1:5433/alphazee_test?sslmode=disable",
        "sqlite:///alphazee_test.db",
    ],
)
def test_capacity_benchmark_refuses_non_disposable_urls(bad_url):
    with pytest.raises(RuntimeError):
        validate_benchmark_url(bad_url)


def test_capacity_baseline_measures_checkout_export_and_cleanup(test_engine):
    report = run_capacity_baseline(
        test_engine,
        checkout_workers=6,
        export_orders=120,
        cleanup_rows=300,
    )
    burst = report["checkout_burst"]
    assert burst["ordered"] == 3
    assert burst["conflicts"] == 3
    assert burst["latency"]["count"] == 6
    assert burst["latency"]["p95_ms"] >= 0.0

    export = report["export_pipeline"]
    assert export["worker_ran"] is True
    assert export["state"] == "ready"
    assert export["gzip_bytes"] > 0
    assert export["export_duration_ms"] >= 0.0
    assert export["concurrent_readiness_probes"]["count"] >= 1

    cleanup = report["cleanup_lag"]
    assert cleanup["seeded_rows"] == 600
    assert cleanup["batches"] >= 2
    assert cleanup["duration_ms"] >= 0.0

