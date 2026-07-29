"""Tests for the OAT SKU benchmark input and acceptance calculations."""

import csv
from pathlib import Path

import pytest

from scripts.benchmark_skus import SKUResult, load_skus, percentile, summarize


def _write_sku_csv(directory: Path, count: int) -> Path:
    csv_path = directory / "skus.csv"
    fieldnames = [
        "sku_id",
        "image_path",
        "length_cm",
        "width_cm",
        "height_cm",
        "material_category",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for index in range(count):
            image_path = directory / "sku-{0}.jpg".format(index)
            image_path.write_bytes(b"\xff\xd8\xff\xd9")
            writer.writerow(
                {
                    "sku_id": "sku-{0:03d}".format(index),
                    "image_path": image_path.name,
                    "length_cm": 220,
                    "width_cm": 94,
                    "height_cm": 86,
                    "material_category": "fabric",
                }
            )
    return csv_path


def test_load_skus_accepts_ten_valid_products(tmp_path: Path) -> None:
    skus = load_skus(_write_sku_csv(tmp_path, 10))

    assert len(skus) == 10
    assert skus[0].length_cm == pytest.approx(220.0)
    assert skus[0].image_path.is_absolute()


def test_load_skus_rejects_sample_smaller_than_oat_gate(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="10-20"):
        load_skus(_write_sku_csv(tmp_path, 9))


def _passing_result(index: int) -> SKUResult:
    return SKUResult(
        sku_id="sku-{0}".format(index),
        success=True,
        duration_seconds=float(index + 1),
        model_id="model-{0:03d}".format(index),
        provider="tripo3d",
        fallback_used=False,
        qa_passed=True,
        qa_status="passed",
        payload_size_mb=1.5,
        max_scale_variance_ratio=0.01,
        asset_headers_passed=True,
    )


def test_summary_passes_when_success_and_primary_thresholds_are_met() -> None:
    results = [_passing_result(index) for index in range(10)]

    summary = summarize(
        results,
        minimum_success_rate=0.9,
        minimum_primary_rate=0.8,
    )

    assert summary["passed"] is True
    assert summary["success_rate"] == pytest.approx(1.0)
    assert summary["tripo_primary_rate"] == pytest.approx(1.0)
    assert summary["p95_duration_seconds"] == pytest.approx(10.0)


def test_summary_fails_when_fallback_rate_is_too_high() -> None:
    results = [_passing_result(index) for index in range(10)]
    for index in range(3):
        results[index].provider = "mock"
        results[index].fallback_used = True

    summary = summarize(
        results,
        minimum_success_rate=0.9,
        minimum_primary_rate=0.8,
    )

    assert summary["passed"] is False
    assert summary["tripo_primary_rate"] == pytest.approx(0.7)


def test_percentile_uses_nearest_rank() -> None:
    values = [float(value) for value in range(1, 21)]

    assert percentile(values, 0.95) == pytest.approx(19.0)
