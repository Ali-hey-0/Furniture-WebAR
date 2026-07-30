"""Run one local furniture pipeline item and print a mobile QR code.

The backend and frontend must already be running. The command deliberately
uses ``sync=true`` so a single OAT item returns a manifest immediately; the
same endpoint can be exercised asynchronously by removing that query flag.
"""

import argparse
import json
import mimetypes
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple
from urllib.parse import quote, urljoin, urlparse

import httpx


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".jfif"}
VIEW_ORDER = ("front", "left", "back", "right")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Submit one furniture item to the local WebAR pipeline."
    )
    parser.add_argument(
        "--assets-dir",
        type=Path,
        default=Path("test_assets"),
        help="Directory containing one or more product photos.",
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="FastAPI origin.",
    )
    parser.add_argument(
        "--mobile-origin",
        default="http://127.0.0.1:3000",
        help="Frontend origin reachable by the scanning phone.",
    )
    parser.add_argument("--length-cm", type=float, required=True)
    parser.add_argument("--width-cm", type=float, required=True)
    parser.add_argument("--height-cm", type=float, required=True)
    parser.add_argument("--material-category", default="fabric")
    parser.add_argument(
        "--timeout-seconds", type=float, default=900.0
    )
    parser.add_argument(
        "--preflight-only",
        action="store_true",
        help="Validate images and print the request without consuming API credits.",
    )
    parser.add_argument(
        "--qr-output",
        type=Path,
        default=Path("artifacts/dry-run/qr.png"),
    )
    return parser.parse_args()


def _ordered_images(directory: Path) -> List[Path]:
    if not directory.is_dir():
        raise ValueError("assets directory does not exist: {0}".format(directory))
    candidates = [
        path
        for path in directory.iterdir()
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
    ]
    if not candidates:
        raise ValueError(
            "no PNG/JPEG/WebP/JFIF images found in {0}".format(directory)
        )

    def sort_key(path: Path) -> Tuple[int, str]:
        stem = path.stem.lower()
        for index, view_name in enumerate(VIEW_ORDER):
            if stem.endswith("_" + view_name) or stem == view_name:
                return index, path.name.lower()
        return len(VIEW_ORDER), path.name.lower()

    ordered = sorted(candidates, key=sort_key)
    if len(ordered) > 4:
        raise ValueError(
            "Tripo native multiview accepts at most four files; "
            "reduce the folder to front/left/back/right"
        )
    return ordered


def _mime_type(path: Path) -> str:
    guessed = mimetypes.guess_type(path.name)[0]
    if path.suffix.lower() == ".jfif":
        return "image/jpeg"
    if guessed not in ("image/jpeg", "image/png", "image/webp"):
        raise ValueError("unsupported image type: {0}".format(path.name))
    return guessed


def _validate_dimensions(args: argparse.Namespace) -> Dict[str, Any]:
    values = {
        "length": args.length_cm,
        "width": args.width_cm,
        "height": args.height_cm,
        "unit": "cm",
    }
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or value <= 0
        for value in values.values()
        if value != "cm"
    ):
        raise ValueError("physical dimensions must be positive numbers")
    return values


def _request_preview(
    image_paths: Sequence[Path],
    dimensions: Dict[str, Any],
    material_category: str,
) -> None:
    print("Preflight passed:")
    for index, path in enumerate(image_paths):
        print("  view[{0}] = {1}".format(index, path))
    print(
        "  dimensions = {0}".format(
            json.dumps(dimensions, ensure_ascii=False, separators=(",", ":"))
        )
    )
    print("  endpoint = POST /api/v1/pipeline/process?sync=true")
    print(
        "  provider mode = server configuration "
        "(Tripo P1 is preferred when its key is configured)"
    )
    print("  material_category = {0}".format(material_category))


def _poll_job(
    client: httpx.Client,
    base_url: str,
    job_id: str,
    timeout_seconds: float,
) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    endpoint = urljoin(
        base_url.rstrip("/") + "/",
        "api/v1/pipeline/jobs/{0}".format(quote(job_id, safe="")),
    )
    while time.monotonic() < deadline:
        response = client.get(endpoint)
        response.raise_for_status()
        payload = response.json()
        status = str(payload.get("status", "")).lower()
        print(
            "job {0}: {1} ({2}%)".format(
                job_id, status, payload.get("progress", 0)
            )
        )
        if status == "completed" and isinstance(payload.get("manifest"), dict):
            return payload["manifest"]
        if status == "failed":
            raise RuntimeError(
                "pipeline job failed: {0}".format(
                    payload.get("error") or payload
                )
            )
        time.sleep(2.0)
    raise TimeoutError("pipeline job polling timed out")


def _print_qr(url: str, output_path: Path) -> None:
    try:
        import qrcode
    except ImportError:
        print(
            "QR output unavailable: install requirements.txt (qrcode[pil]); "
            "the URL above is still valid."
        )
        return

    output_path.parent.mkdir(parents=True, exist_ok=True)
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=8,
        border=4,
    )
    qr.add_data(url)
    qr.make(fit=True)
    qr.make_image(fill_color="black", back_color="white").save(output_path)
    print("QR PNG: {0}".format(output_path.resolve()))

    matrix = qr.get_matrix()
    print("Terminal QR:")
    for row in matrix:
        # ASCII is intentional: legacy Windows consoles commonly use cp1252
        # and cannot encode Unicode block characters.
        print("".join("##" if cell else "  " for cell in row))


def main() -> int:
    args = _parse_args()
    image_paths = _ordered_images(args.assets_dir)
    dimensions = _validate_dimensions(args)
    _request_preview(image_paths, dimensions, args.material_category)
    if args.preflight_only:
        return 0

    base_url = args.base_url.rstrip("/") + "/"
    endpoint = urljoin(base_url, "api/v1/pipeline/process")
    fields = {
        "material_category": args.material_category,
        "dimensions": json.dumps(dimensions, separators=(",", ":")),
    }
    files = [
        (
            "image" if len(image_paths) == 1 else "files",
            (path.name, path.read_bytes(), _mime_type(path)),
        )
        for path in image_paths
    ]
    with httpx.Client(timeout=args.timeout_seconds, follow_redirects=True) as client:
        response = client.post(
            endpoint,
            params={"sync": "true"},
            data=fields,
            files=files,
            headers={"Accept": "application/json"},
        )
        if response.status_code == 202:
            accepted = response.json()
            manifest = _poll_job(
                client,
                base_url,
                str(accepted["job_id"]),
                args.timeout_seconds,
            )
        else:
            response.raise_for_status()
            manifest = response.json()

    model_id = str(manifest["model_id"])
    mobile_url = urljoin(
        args.mobile_origin.rstrip("/") + "/",
        "ar/{0}".format(quote(model_id, safe="")),
    )
    print("\nPipeline completed:")
    print("  model_id = {0}".format(model_id))
    print("  geometry_url = {0}".format(manifest.get("geometry_url")))
    print("  usdz_url = {0}".format(manifest.get("usdz_url")))
    print("  dimensions = {0}".format(json.dumps(manifest.get("dimensions"))))
    print("  qa_status = {0}".format(manifest.get("qa_status")))
    print("  mobile viewer = {0}".format(mobile_url))
    parsed_mobile = urlparse(mobile_url)
    if parsed_mobile.scheme != "https":
        print(
            "WARNING: mobile AR requires an HTTPS origin; use an ngrok "
            "or Cloudflare Tunnel URL instead of this local URL."
        )
    _print_qr(mobile_url, args.qr_output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
