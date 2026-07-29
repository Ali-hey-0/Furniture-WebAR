"""Build deterministic GLB/USDZ fallback assets for backend and frontend."""

import argparse
import logging
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Optional, Sequence

from pxr import Sdf, UsdUtils


LOGGER = logging.getLogger("build_ar_fixtures")
PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCE_USDA = PROJECT_ROOT / "app" / "fixtures" / "fallback_sofa.usda"
BACKEND_USDZ = PROJECT_ROOT / "app" / "fixtures" / "fallback_sofa.usdz"
SOURCE_GLB = PROJECT_ROOT / "app" / "fixtures" / "fallback_sofa.glb"
FRONTEND_FIXTURE_DIR = PROJECT_ROOT / "frontend" / "public" / "mocks"


def validate_usdz_file(path: Path) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError("USDZ package was not created")
    with zipfile.ZipFile(str(path), "r") as archive:
        names = archive.namelist()
        if not names or not names[0].lower().endswith(
            (".usd", ".usda", ".usdc")
        ):
            raise RuntimeError("USDZ package has no root USD layer")
        if archive.testzip() is not None:
            raise RuntimeError("USDZ package contains a corrupt entry")
        if any(
            entry.compress_type != zipfile.ZIP_STORED
            for entry in archive.infolist()
        ):
            raise RuntimeError("USDZ entries must be uncompressed")


def build_fixtures() -> None:
    if not SOURCE_USDA.is_file():
        raise FileNotFoundError(str(SOURCE_USDA))
    if not SOURCE_GLB.is_file():
        raise FileNotFoundError(str(SOURCE_GLB))

    BACKEND_USDZ.unlink(missing_ok=True)
    created = UsdUtils.CreateNewUsdzPackage(
        Sdf.AssetPath(str(SOURCE_USDA)),
        str(BACKEND_USDZ),
    )
    if not created:
        raise RuntimeError("usd-core failed to create fallback USDZ")
    validate_usdz_file(BACKEND_USDZ)

    FRONTEND_FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(
        str(BACKEND_USDZ),
        str(FRONTEND_FIXTURE_DIR / "fallback_sofa.usdz"),
    )
    shutil.copyfile(
        str(SOURCE_GLB),
        str(FRONTEND_FIXTURE_DIR / "fallback_sofa.glb"),
    )
    LOGGER.info(
        "AR fixtures built",
        extra={
            "event": "ar_fixtures_built",
            "usdz_bytes": BACKEND_USDZ.stat().st_size,
            "glb_bytes": SOURCE_GLB.stat().st_size,
        },
    )


def parse_arguments(
    argv: Optional[Sequence[str]] = None,
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build deterministic WebAR fallback fixtures."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate existing fixtures without rebuilding them.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    arguments = parse_arguments(argv)
    if arguments.check:
        validate_usdz_file(BACKEND_USDZ)
        validate_usdz_file(
            FRONTEND_FIXTURE_DIR / "fallback_sofa.usdz"
        )
        if not (FRONTEND_FIXTURE_DIR / "fallback_sofa.glb").is_file():
            raise RuntimeError("frontend fallback GLB is missing")
        return 0
    build_fixtures()
    return 0


if __name__ == "__main__":
    sys.exit(main())
