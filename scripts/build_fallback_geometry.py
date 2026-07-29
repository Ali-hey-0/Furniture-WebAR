"""Regenerate the deterministic offline furniture GLB fixture."""

from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.fallback_geometry import build_fallback_sofa_glb  # noqa: E402


OUTPUT_PATH = PROJECT_ROOT / "app" / "fixtures" / "fallback_sofa.glb"


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_bytes(build_fallback_sofa_glb())


if __name__ == "__main__":
    main()
