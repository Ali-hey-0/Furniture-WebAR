"""Convert a GLB to USDZ inside Blender's Python runtime."""

import argparse
import logging
import sys
from pathlib import Path
from typing import Any, List, Optional, Sequence


LOGGER = logging.getLogger("blender_usdz")

try:
    import bpy
except ImportError:
    bpy = None


def extract_script_arguments(
    argv: Optional[Sequence[str]] = None,
) -> List[str]:
    source = list(sys.argv if argv is None else argv)
    if "--" in source:
        return source[source.index("--") + 1 :]
    return source if argv is not None else []


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Convert one GLB furniture asset to USDZ."
    )
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    return parser


def parse_arguments(
    argv: Optional[Sequence[str]] = None,
) -> argparse.Namespace:
    return build_argument_parser().parse_args(
        extract_script_arguments(argv)
    )


def _require_blender() -> Any:
    if bpy is None:
        raise RuntimeError(
            "blender_usdz.py must run inside Blender"
        )
    return bpy


def convert_glb_to_usdz(input_path: Path, output_path: Path) -> None:
    blender = _require_blender()
    resolved_input = input_path.expanduser().resolve()
    resolved_output = output_path.expanduser().resolve()
    if not resolved_input.is_file():
        raise FileNotFoundError(str(resolved_input))
    if resolved_input.suffix.lower() != ".glb":
        raise ValueError("input file must use the .glb extension")
    if resolved_output.suffix.lower() != ".usdz":
        raise ValueError("output file must use the .usdz extension")

    resolved_output.parent.mkdir(parents=True, exist_ok=True)
    blender.ops.object.select_all(action="SELECT")
    blender.ops.object.delete(use_global=False)
    import_result = blender.ops.import_scene.gltf(
        filepath=str(resolved_input)
    )
    if "FINISHED" not in import_result:
        raise RuntimeError("Blender failed to import the GLB")

    try:
        export_result = blender.ops.wm.usd_export(
            filepath=str(resolved_output),
            selected_objects_only=False,
            export_materials=True,
            export_textures=True,
            overwrite_textures=True,
            relative_paths=True,
        )
    except TypeError:
        export_result = blender.ops.wm.usd_export(
            filepath=str(resolved_output)
        )
    if "FINISHED" not in export_result:
        raise RuntimeError("Blender USDZ export did not finish")
    if (
        not resolved_output.is_file()
        or resolved_output.stat().st_size == 0
    ):
        raise RuntimeError("Blender did not create a USDZ package")


def main(argv: Optional[Sequence[str]] = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    arguments = parse_arguments(argv)
    convert_glb_to_usdz(arguments.input, arguments.output)
    LOGGER.info(
        "USDZ export completed",
        extra={
            "event": "blender_usdz_export_completed",
            "output_path": str(arguments.output),
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
