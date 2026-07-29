"""Run a sequential 10-20 SKU OAT benchmark against the public pipeline."""

import argparse
import csv
import json
import math
import mimetypes
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import httpx


EXPECTED_GLB_TYPES = {
    "application/octet-stream",
    "model/gltf-binary",
}
EXPECTED_USDZ_TYPES = {
    "application/octet-stream",
    "model/vnd.usdz+zip",
}
EXPECTED_TEXTURE_TYPES = {
    "application/octet-stream",
    "image/ktx2",
    "image/png",
    "image/webp",
}


@dataclass(frozen=True)
class SKUInput:
    sku_id: str
    image_path: Path
    length_cm: float
    width_cm: float
    height_cm: float
    material_category: str


@dataclass
class SKUResult:
    sku_id: str
    success: bool
    duration_seconds: float
    job_id: Optional[str] = None
    model_id: Optional[str] = None
    provider: Optional[str] = None
    fallback_used: Optional[bool] = None
    qa_passed: Optional[bool] = None
    qa_status: Optional[str] = None
    payload_size_mb: Optional[float] = None
    max_scale_variance_ratio: Optional[float] = None
    asset_headers_passed: Optional[bool] = None
    error: Optional[str] = None


def _required_float(row: Dict[str, str], field_name: str, row_number: int) -> float:
    try:
        value = float((row.get(field_name) or "").strip())
    except ValueError as exc:
        raise ValueError(
            "row {0}: {1} must be numeric".format(row_number, field_name)
        ) from exc
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(
            "row {0}: {1} must be positive".format(row_number, field_name)
        )
    return value


def load_skus(
    csv_path: Path,
    minimum_count: int = 10,
    maximum_count: int = 20,
) -> List[SKUInput]:
    resolved_csv = csv_path.expanduser().resolve()
    if not resolved_csv.is_file():
        raise ValueError("SKU CSV does not exist: {0}".format(resolved_csv))
    rows = []  # type: List[SKUInput]
    seen_ids = set()
    with resolved_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required_columns = {
            "sku_id",
            "image_path",
            "length_cm",
            "width_cm",
            "height_cm",
        }
        missing_columns = required_columns.difference(reader.fieldnames or [])
        if missing_columns:
            raise ValueError(
                "SKU CSV is missing columns: {0}".format(
                    ", ".join(sorted(missing_columns))
                )
            )
        for row_number, row in enumerate(reader, start=2):
            sku_id = (row.get("sku_id") or "").strip()
            if not sku_id:
                raise ValueError("row {0}: sku_id is empty".format(row_number))
            if sku_id in seen_ids:
                raise ValueError(
                    "row {0}: duplicate sku_id {1}".format(row_number, sku_id)
                )
            seen_ids.add(sku_id)
            raw_image_path = (row.get("image_path") or "").strip()
            image_path = Path(raw_image_path).expanduser()
            if not image_path.is_absolute():
                image_path = resolved_csv.parent / image_path
            image_path = image_path.resolve()
            if not image_path.is_file():
                raise ValueError(
                    "row {0}: image does not exist: {1}".format(
                        row_number, image_path
                    )
                )
            material_category = (
                (row.get("material_category") or "fabric").strip().lower()
            )
            rows.append(
                SKUInput(
                    sku_id=sku_id,
                    image_path=image_path,
                    length_cm=_required_float(
                        row, "length_cm", row_number
                    ),
                    width_cm=_required_float(
                        row, "width_cm", row_number
                    ),
                    height_cm=_required_float(
                        row, "height_cm", row_number
                    ),
                    material_category=material_category,
                )
            )
    if not minimum_count <= len(rows) <= maximum_count:
        raise ValueError(
            "OAT requires {0}-{1} SKUs; received {2}".format(
                minimum_count, maximum_count, len(rows)
            )
        )
    return rows


def percentile(values: Sequence[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, int(math.ceil(ratio * len(ordered))) - 1)
    return float(ordered[index])


def _safe_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
        return json.dumps(payload, ensure_ascii=False)[:500]
    except ValueError:
        return response.text.strip()[:500] or response.reason_phrase


def _head_asset(
    client: httpx.Client,
    url: str,
    expected_content_types: Sequence[str],
) -> Tuple[bool, str]:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        return False, "asset URL is not absolute HTTPS"
    try:
        response = client.head(url)
    except httpx.HTTPError as exc:
        return False, "asset HEAD failed: {0}".format(type(exc).__name__)
    if not response.is_success:
        return False, "asset returned HTTP {0}".format(response.status_code)
    content_type = response.headers.get("content-type", "").split(";", 1)[0]
    if content_type.lower() not in expected_content_types:
        return False, "unexpected content type {0}".format(
            content_type or "<missing>"
        )
    if response.headers.get("access-control-allow-origin") != "*":
        return False, "asset is missing wildcard CORS"
    return True, ""


def validate_manifest_assets(
    client: httpx.Client, manifest: Dict[str, Any]
) -> Tuple[bool, str]:
    checks = [
        (
            str(manifest.get("geometry_url", "")),
            EXPECTED_GLB_TYPES,
        )
    ]
    usdz_url = manifest.get("usdz_url")
    if usdz_url:
        checks.append((str(usdz_url), EXPECTED_USDZ_TYPES))
    zones = manifest.get("zones")
    if not isinstance(zones, dict):
        return False, "manifest zones are missing"
    for material_maps in zones.values():
        if not isinstance(material_maps, dict):
            return False, "manifest material maps are invalid"
        for map_name in ("albedo_url", "normal_url", "orm_url"):
            checks.append(
                (str(material_maps.get(map_name, "")), EXPECTED_TEXTURE_TYPES)
            )
    for url, expected_types in checks:
        passed, diagnostic = _head_asset(client, url, expected_types)
        if not passed:
            return False, "{0}: {1}".format(url[:180], diagnostic)
    return True, ""


def _poll_job(
    client: httpx.Client,
    jobs_url: str,
    job_id: str,
    poll_interval: float,
    timeout_seconds: float,
) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while True:
        response = client.get("{0}/{1}".format(jobs_url, job_id))
        if not response.is_success:
            raise RuntimeError(
                "job poll returned HTTP {0}: {1}".format(
                    response.status_code, _safe_error(response)
                )
            )
        payload = response.json()
        status = payload.get("status")
        if status == "completed":
            manifest = payload.get("manifest")
            if not isinstance(manifest, dict):
                raise RuntimeError("completed job has no manifest")
            return manifest
        if status == "failed":
            raise RuntimeError(
                "pipeline job failed: {0}".format(
                    str(payload.get("error") or "unknown error")[:500]
                )
            )
        if status != "processing":
            raise RuntimeError(
                "pipeline returned unsupported status {0}".format(status)
            )
        if time.monotonic() >= deadline:
            raise RuntimeError("pipeline job polling timed out")
        time.sleep(poll_interval)


def benchmark_sku(
    client: httpx.Client,
    sku: SKUInput,
    process_url: str,
    jobs_url: str,
    poll_interval: float,
    timeout_seconds: float,
    check_assets: bool,
) -> SKUResult:
    started_at = time.monotonic()
    result = SKUResult(
        sku_id=sku.sku_id,
        success=False,
        duration_seconds=0.0,
    )
    mime_type = mimetypes.guess_type(str(sku.image_path))[0] or "image/jpeg"
    dimensions = {
        "length": sku.length_cm,
        "width": sku.width_cm,
        "height": sku.height_cm,
        "unit": "cm",
    }
    try:
        with sku.image_path.open("rb") as image_handle:
            response = client.post(
                process_url,
                files={
                    "image": (
                        sku.image_path.name,
                        image_handle,
                        mime_type,
                    )
                },
                data={
                    "material_category": sku.material_category,
                    "dimensions": json.dumps(dimensions),
                },
            )
        if response.status_code != 202:
            raise RuntimeError(
                "submission returned HTTP {0}: {1}".format(
                    response.status_code, _safe_error(response)
                )
            )
        accepted = response.json()
        job_id = accepted.get("job_id")
        if not isinstance(job_id, str) or not job_id.startswith("job_"):
            raise RuntimeError("submission did not return a valid job_id")
        result.job_id = job_id
        manifest = _poll_job(
            client,
            jobs_url,
            job_id,
            poll_interval,
            timeout_seconds,
        )

        provenance = manifest.get("geometry_provenance") or {}
        result.model_id = str(manifest.get("model_id") or "") or None
        result.provider = str(provenance.get("provider") or "") or None
        result.fallback_used = bool(provenance.get("fallback_used", False))
        result.qa_passed = bool(manifest.get("qa_passed", False))
        result.qa_status = str(manifest.get("qa_status") or "") or None
        payload_size = manifest.get("payload_size_mb")
        if isinstance(payload_size, (int, float)):
            result.payload_size_mb = float(payload_size)
        scale_qa = manifest.get("scale_qa") or {}
        variance = scale_qa.get("variance_ratios") or {}
        ratio_values = [
            float(value)
            for value in variance.values()
            if isinstance(value, (int, float))
        ]
        if ratio_values:
            result.max_scale_variance_ratio = max(ratio_values)
        if check_assets:
            asset_passed, diagnostic = validate_manifest_assets(
                client, manifest
            )
            result.asset_headers_passed = asset_passed
            if not asset_passed:
                raise RuntimeError(diagnostic)
        else:
            result.asset_headers_passed = None
        if not result.qa_passed:
            raise RuntimeError("manifest did not pass QA")
        if result.payload_size_mb is None or result.payload_size_mb > 5.0:
            raise RuntimeError("manifest exceeds the 5 MB payload budget")
        result.success = True
    except (OSError, ValueError, RuntimeError, httpx.HTTPError) as exc:
        result.error = str(exc)[:500]
    finally:
        result.duration_seconds = round(time.monotonic() - started_at, 3)
    return result


def summarize(
    results: Sequence[SKUResult],
    minimum_success_rate: float,
    minimum_primary_rate: float,
) -> Dict[str, Any]:
    count = len(results)
    successful = [result for result in results if result.success]
    primary = [
        result
        for result in successful
        if result.provider == "tripo3d" and not result.fallback_used
    ]
    qa_passed = [result for result in results if result.qa_passed]
    asset_passed = [
        result
        for result in results
        if result.asset_headers_passed is not False
    ]
    success_rate = len(successful) / float(count) if count else 0.0
    primary_rate = len(primary) / float(count) if count else 0.0
    qa_rate = len(qa_passed) / float(count) if count else 0.0
    asset_rate = len(asset_passed) / float(count) if count else 0.0
    durations = [result.duration_seconds for result in results]
    passed = (
        success_rate >= minimum_success_rate
        and primary_rate >= minimum_primary_rate
        and qa_rate >= minimum_success_rate
        and asset_rate >= minimum_success_rate
        and len(
            {
                result.model_id
                for result in successful
                if result.model_id is not None
            }
        )
        == len(successful)
    )
    return {
        "passed": passed,
        "sku_count": count,
        "success_count": len(successful),
        "success_rate": round(success_rate, 4),
        "tripo_primary_rate": round(primary_rate, 4),
        "qa_pass_rate": round(qa_rate, 4),
        "asset_header_pass_rate": round(asset_rate, 4),
        "mean_duration_seconds": round(
            sum(durations) / float(len(durations)), 3
        )
        if durations
        else 0.0,
        "p95_duration_seconds": round(percentile(durations, 0.95), 3),
        "maximum_payload_size_mb": max(
            (
                result.payload_size_mb
                for result in results
                if result.payload_size_mb is not None
            ),
            default=0.0,
        ),
        "maximum_scale_variance_ratio": max(
            (
                result.max_scale_variance_ratio
                for result in results
                if result.max_scale_variance_ratio is not None
            ),
            default=0.0,
        ),
        "minimum_success_rate": minimum_success_rate,
        "minimum_tripo_primary_rate": minimum_primary_rate,
    }


def _write_reports(
    output_dir: Path,
    results: Sequence[SKUResult],
    summary: Dict[str, Any],
    api_url: str,
) -> Tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json_path = output_dir / "oat-benchmark-{0}.json".format(timestamp)
    csv_path = output_dir / "oat-benchmark-{0}.csv".format(timestamp)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "api_url": api_url,
        "summary": summary,
        "results": [asdict(result) for result in results],
    }
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        fieldnames = list(asdict(results[0]).keys()) if results else []
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for result in results:
            writer.writerow(asdict(result))
    return json_path, csv_path


def parse_arguments(arguments: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Benchmark 10-20 furniture SKUs through the OAT pipeline."
    )
    parser.add_argument("--csv", required=True, type=Path)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--output-dir", type=Path, default=Path("reports"))
    parser.add_argument("--poll-interval", type=float, default=5.0)
    parser.add_argument("--job-timeout", type=float, default=900.0)
    parser.add_argument("--minimum-success-rate", type=float, default=0.90)
    parser.add_argument("--minimum-tripo-rate", type=float, default=0.80)
    parser.add_argument("--skip-asset-checks", action="store_true")
    parser.add_argument(
        "--allow-http",
        action="store_true",
        help="Allow a non-HTTPS API only for local development.",
    )
    return parser.parse_args(arguments)


def main(arguments: Optional[Sequence[str]] = None) -> int:
    options = parse_arguments(arguments)
    api_url = options.api_url.rstrip("/")
    parsed_api_url = urlparse(api_url)
    if (
        parsed_api_url.scheme not in (("http", "https") if options.allow_http else ("https",))
        or not parsed_api_url.netloc
    ):
        print("api-url must be an absolute HTTPS URL", file=sys.stderr)
        return 2
    try:
        skus = load_skus(options.csv)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    timeout = httpx.Timeout(
        connect=15.0,
        read=max(180.0, options.poll_interval + 15.0),
        write=180.0,
        pool=15.0,
    )
    results = []  # type: List[SKUResult]
    with httpx.Client(
        timeout=timeout,
        follow_redirects=False,
        headers={"User-Agent": "ARCore-OAT-Benchmark/1.0"},
    ) as client:
        health = client.get("{0}/health".format(api_url))
        if not health.is_success:
            print(
                "API health check failed with HTTP {0}".format(
                    health.status_code
                ),
                file=sys.stderr,
            )
            return 2
        for index, sku in enumerate(skus, start=1):
            print(
                "[{0}/{1}] processing {2}".format(
                    index, len(skus), sku.sku_id
                ),
                flush=True,
            )
            result = benchmark_sku(
                client=client,
                sku=sku,
                process_url="{0}/api/v1/pipeline/process".format(api_url),
                jobs_url="{0}/api/v1/pipeline/jobs".format(api_url),
                poll_interval=options.poll_interval,
                timeout_seconds=options.job_timeout,
                check_assets=not options.skip_asset_checks,
            )
            results.append(result)
            print(
                "  {0} in {1:.1f}s provider={2}".format(
                    "PASS" if result.success else "FAIL",
                    result.duration_seconds,
                    result.provider or "unknown",
                ),
                flush=True,
            )

    summary = summarize(
        results,
        minimum_success_rate=options.minimum_success_rate,
        minimum_primary_rate=options.minimum_tripo_rate,
    )
    json_path, csv_path = _write_reports(
        options.output_dir, results, summary, api_url
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("JSON report: {0}".format(json_path.resolve()))
    print("CSV report: {0}".format(csv_path.resolve()))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
