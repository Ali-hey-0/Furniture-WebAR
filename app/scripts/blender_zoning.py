"""Split a GLB into furniture zones and generate UVs inside Blender.

Invocation:

    blender --background --factory-startup --python-exit-code 1 \
        --python blender_zoning.py -- \
        --input input.glb --output output.glb --leg-ratio 0.225

Argument parsing deliberately remains importable under standard CPython so it
can be unit tested without a Blender installation.
"""

import argparse
import logging
import math
import sys
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple


LOGGER = logging.getLogger("blender_zoning")

DEFAULT_LEG_HEIGHT_RATIO = 0.225
DEFAULT_TARGET_TRIANGLES = 50_000
MIN_TARGET_TRIANGLES = 1_000
MAX_TARGET_TRIANGLES = 149_000
MIN_LEG_HEIGHT_RATIO = 0.20
MAX_LEG_HEIGHT_RATIO = 0.25
SMART_UV_ANGLE_LIMIT_DEGREES = 66.0
SMART_UV_ISLAND_MARGIN = 0.02
GEOMETRY_EPSILON = 1.0e-6

try:
    import bpy
    from mathutils import Vector
except ImportError:
    bpy = None
    Vector = None


def extract_script_arguments(argv: Optional[Sequence[str]] = None) -> List[str]:
    """Extract arguments following Blender's ``--`` script separator."""

    source_arguments = list(sys.argv if argv is None else argv)
    if "--" in source_arguments:
        separator_index = source_arguments.index("--")
        return source_arguments[separator_index + 1 :]
    if argv is not None:
        return source_arguments
    return []


def _leg_ratio(value: str) -> float:
    try:
        ratio = float(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("leg ratio must be numeric") from exc
    if not MIN_LEG_HEIGHT_RATIO <= ratio <= MAX_LEG_HEIGHT_RATIO:
        raise argparse.ArgumentTypeError(
            "leg ratio must be between {0:.2f} and {1:.2f}".format(
                MIN_LEG_HEIGHT_RATIO, MAX_LEG_HEIGHT_RATIO
            )
        )
    return ratio


def _target_triangles(value: str) -> int:
    try:
        target = int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            "target triangles must be an integer"
        ) from exc
    if not MIN_TARGET_TRIANGLES <= target <= MAX_TARGET_TRIANGLES:
        raise argparse.ArgumentTypeError(
            "target triangles must be between {0} and {1}".format(
                MIN_TARGET_TRIANGLES, MAX_TARGET_TRIANGLES
            )
        )
    return target


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Split, UV unwrap, normalize, and export a furniture GLB."
    )
    parser.add_argument(
        "--input",
        required=True,
        type=Path,
        dest="input_path",
        help="Input GLB path.",
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        dest="output_path",
        help="Output GLB path.",
    )
    parser.add_argument(
        "--leg-ratio",
        type=_leg_ratio,
        default=DEFAULT_LEG_HEIGHT_RATIO,
        help="Bottom bounding-box fraction assigned to zone_legs.",
    )
    parser.add_argument(
        "--target-triangles",
        type=_target_triangles,
        default=DEFAULT_TARGET_TRIANGLES,
        help="Maximum delivery triangle target before GLB export.",
    )
    return parser


def parse_arguments(
    argv: Optional[Sequence[str]] = None,
) -> argparse.Namespace:
    return build_argument_parser().parse_args(extract_script_arguments(argv))


def _require_blender_runtime() -> None:
    if bpy is None or Vector is None:
        raise RuntimeError(
            "blender_zoning.py must be executed by Blender's Python runtime"
        )


def _activate_only(mesh_object: Any) -> None:
    if bpy.context.object is not None and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
    mesh_object.hide_set(False)
    mesh_object.hide_viewport = False
    mesh_object.select_set(True)
    bpy.context.view_layer.objects.active = mesh_object


def _clear_scene() -> None:
    if bpy.context.object is not None and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for mesh_data in list(bpy.data.meshes):
        if mesh_data.users == 0:
            bpy.data.meshes.remove(mesh_data)


def _join_imported_meshes() -> Any:
    mesh_objects = [
        mesh_object
        for mesh_object in bpy.context.scene.objects
        if mesh_object.type == "MESH"
    ]
    if not mesh_objects:
        raise RuntimeError("input GLB contains no mesh objects")

    bpy.ops.object.select_all(action="DESELECT")
    for mesh_object in mesh_objects:
        world_matrix = mesh_object.matrix_world.copy()
        mesh_object.parent = None
        mesh_object.matrix_world = world_matrix
        mesh_object.hide_set(False)
        mesh_object.hide_viewport = False
        mesh_object.select_set(True)

    bpy.context.view_layer.objects.active = mesh_objects[0]
    if len(mesh_objects) > 1:
        bpy.ops.object.join()
    combined = bpy.context.view_layer.objects.active
    if combined is None or combined.type != "MESH":
        raise RuntimeError("failed to combine imported mesh objects")

    _activate_only(combined)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    # GLB hierarchy empties/cameras are not needed after transforms are baked.
    for scene_object in list(bpy.data.objects):
        if scene_object != combined:
            bpy.data.objects.remove(scene_object, do_unlink=True)
    combined.name = "source_geometry"
    combined.data.name = "source_geometry_mesh"
    return combined


def _object_z_bounds(mesh_object: Any) -> Tuple[float, float]:
    if not mesh_object.data.vertices:
        raise RuntimeError("imported mesh contains no vertices")
    z_values = [
        float((mesh_object.matrix_world @ vertex.co).z)
        for vertex in mesh_object.data.vertices
    ]
    return min(z_values), max(z_values)


def _duplicate_mesh_object(source: Any, name: str) -> Any:
    duplicate = source.copy()
    duplicate.data = source.data.copy()
    duplicate.name = name
    duplicate.data.name = "{0}_mesh".format(name)
    bpy.context.collection.objects.link(duplicate)
    return duplicate


def _bisect_zone(
    mesh_object: Any, split_height: float, keep_above: bool
) -> bool:
    _activate_only(mesh_object)
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        bpy.ops.mesh.select_all(action="SELECT")
        result = bpy.ops.mesh.bisect(
            plane_co=(0.0, 0.0, split_height),
            plane_no=(0.0, 0.0, 1.0),
            use_fill=True,
            clear_inner=keep_above,
            clear_outer=not keep_above,
            threshold=GEOMETRY_EPSILON,
        )
        if "FINISHED" not in result:
            return False
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
    mesh_object.data.update()
    return (
        len(mesh_object.data.vertices) >= 3
        and len(mesh_object.data.polygons) >= 1
    )


def _remove_object(mesh_object: Any) -> None:
    mesh_data = mesh_object.data if mesh_object.type == "MESH" else None
    bpy.data.objects.remove(mesh_object, do_unlink=True)
    if mesh_data is not None and mesh_data.users == 0:
        bpy.data.meshes.remove(mesh_data)


def _split_into_zones(
    source: Any, leg_height_ratio: float
) -> List[Any]:
    minimum_z, maximum_z = _object_z_bounds(source)
    total_height = maximum_z - minimum_z
    if total_height <= GEOMETRY_EPSILON:
        source.name = "zone_body"
        source.data.name = "zone_body_mesh"
        LOGGER.warning(
            "Mesh has negligible height; exporting body-only fallback",
            extra={"event": "blender_zoning_body_only"},
        )
        return [source]

    split_height = minimum_z + total_height * leg_height_ratio
    has_below = any(
        float((source.matrix_world @ vertex.co).z)
        < split_height - GEOMETRY_EPSILON
        for vertex in source.data.vertices
    )
    has_above = any(
        float((source.matrix_world @ vertex.co).z)
        > split_height + GEOMETRY_EPSILON
        for vertex in source.data.vertices
    )
    if not has_below or not has_above:
        source.name = "zone_body"
        source.data.name = "zone_body_mesh"
        LOGGER.warning(
            "Mesh does not cross zoning plane; exporting body-only fallback",
            extra={"event": "blender_zoning_body_only"},
        )
        return [source]

    body = _duplicate_mesh_object(source, "zone_body")
    legs = _duplicate_mesh_object(source, "zone_legs")
    try:
        body_valid = _bisect_zone(body, split_height, keep_above=True)
        legs_valid = _bisect_zone(legs, split_height, keep_above=False)
    except Exception:
        LOGGER.exception(
            "Spatial mesh split failed; reverting to body-only geometry",
            extra={"event": "blender_zoning_split_failed"},
        )
        body_valid = False
        legs_valid = False

    if not body_valid or not legs_valid:
        _remove_object(body)
        _remove_object(legs)
        source.name = "zone_body"
        source.data.name = "zone_body_mesh"
        return [source]

    _remove_object(source)
    body.name = "zone_body"
    body.data.name = "zone_body_mesh"
    legs.name = "zone_legs"
    legs.data.name = "zone_legs_mesh"
    LOGGER.info(
        "Mesh spatial zoning completed",
        extra={
            "event": "blender_zoning_split_completed",
            "split_height": split_height,
            "leg_height_ratio": leg_height_ratio,
        },
    )
    return [body, legs]


def _normalize_zones(zone_objects: Sequence[Any]) -> None:
    world_coordinates = []
    for zone_object in zone_objects:
        world_coordinates.extend(
            [
                zone_object.matrix_world @ vertex.co
                for vertex in zone_object.data.vertices
            ]
        )
    if not world_coordinates:
        raise RuntimeError("zoned mesh contains no vertices")

    minimum_x = min(float(coordinate.x) for coordinate in world_coordinates)
    maximum_x = max(float(coordinate.x) for coordinate in world_coordinates)
    minimum_y = min(float(coordinate.y) for coordinate in world_coordinates)
    maximum_y = max(float(coordinate.y) for coordinate in world_coordinates)
    minimum_z = min(float(coordinate.z) for coordinate in world_coordinates)
    translation = Vector(
        (
            -(minimum_x + maximum_x) * 0.5,
            -(minimum_y + maximum_y) * 0.5,
            -minimum_z,
        )
    )

    # Object transforms are identity after import joining and application.
    # Moving mesh data keeps every zone pivot at the shared world origin.
    for zone_object in zone_objects:
        inverse_world = zone_object.matrix_world.inverted()
        local_translation = inverse_world.to_3x3() @ translation
        for vertex in zone_object.data.vertices:
            vertex.co += local_translation
        zone_object.data.update()
        zone_object.location = (0.0, 0.0, 0.0)
        zone_object.rotation_euler = (0.0, 0.0, 0.0)
        zone_object.scale = (1.0, 1.0, 1.0)


def _decimate_zones(
    zone_objects: Sequence[Any], target_triangles: int
) -> None:
    """Triangulate and proportionally decimate the complete furniture asset."""

    for zone_object in zone_objects:
        _activate_only(zone_object)
        triangulate = zone_object.modifiers.new(
            name="webar_triangulate", type="TRIANGULATE"
        )
        result = bpy.ops.object.modifier_apply(modifier=triangulate.name)
        if "FINISHED" not in result:
            raise RuntimeError(
                "triangulation failed for {0}".format(zone_object.name)
            )

    source_triangles = sum(
        len(zone_object.data.polygons) for zone_object in zone_objects
    )
    if source_triangles <= target_triangles:
        return

    # Leave a small margin for exporter-side triangulation around bisected caps.
    ratio = min(
        1.0,
        max(0.001, (target_triangles * 0.96) / float(source_triangles)),
    )
    for zone_object in zone_objects:
        _activate_only(zone_object)
        modifier = zone_object.modifiers.new(
            name="webar_decimate", type="DECIMATE"
        )
        modifier.decimate_type = "COLLAPSE"
        modifier.ratio = ratio
        modifier.use_collapse_triangulate = True
        result = bpy.ops.object.modifier_apply(modifier=modifier.name)
        if "FINISHED" not in result:
            raise RuntimeError(
                "decimation failed for {0}".format(zone_object.name)
            )
        zone_object.data.update()

    result_triangles = sum(
        len(zone_object.data.polygons) for zone_object in zone_objects
    )
    if result_triangles > target_triangles:
        raise RuntimeError(
            "decimation output exceeds target: {0} > {1}".format(
                result_triangles, target_triangles
            )
        )
    LOGGER.info(
        "Mesh decimation completed",
        extra={
            "event": "blender_decimation_completed",
            "source_triangles": source_triangles,
            "result_triangles": result_triangles,
            "target_triangles": target_triangles,
        },
    )


def _smart_uv_unwrap(mesh_object: Any) -> None:
    if len(mesh_object.data.polygons) == 0:
        raise RuntimeError(
            "{0} contains no faces for UV unwrapping".format(mesh_object.name)
        )
    _activate_only(mesh_object)
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        bpy.ops.mesh.select_all(action="SELECT")
        result = bpy.ops.uv.smart_project(
            angle_limit=math.radians(SMART_UV_ANGLE_LIMIT_DEGREES),
            island_margin=SMART_UV_ISLAND_MARGIN,
        )
        if "FINISHED" not in result:
            raise RuntimeError(
                "smart UV projection failed for {0}".format(mesh_object.name)
            )
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
    mesh_object.data.update()
    if len(mesh_object.data.uv_layers) == 0:
        raise RuntimeError(
            "smart UV projection produced no UV layer for {0}".format(
                mesh_object.name
            )
        )


def _has_meaningful_uv_mapping(mesh_object: Any) -> bool:
    """Return whether imported provider UVs can be preserved safely.

    Re-projecting a textured Tripo/Meshy mesh invalidates the relationship
    between its baked multi-view images and the surface. Bisect/decimation
    preserve loop UV data, so only genuinely missing or collapsed UV layers
    should enter Smart UV Project.
    """

    uv_layers = mesh_object.data.uv_layers
    if len(uv_layers) == 0 or uv_layers.active is None:
        return False
    coordinates = [loop.uv for loop in uv_layers.active.data]
    if len(coordinates) < 3:
        return False
    minimum_u = min(float(coordinate.x) for coordinate in coordinates)
    maximum_u = max(float(coordinate.x) for coordinate in coordinates)
    minimum_v = min(float(coordinate.y) for coordinate in coordinates)
    maximum_v = max(float(coordinate.y) for coordinate in coordinates)
    return (
        maximum_u - minimum_u > GEOMETRY_EPSILON
        or maximum_v - minimum_v > GEOMETRY_EPSILON
    )


def _ensure_uv_mapping(mesh_object: Any) -> None:
    if _has_meaningful_uv_mapping(mesh_object):
        LOGGER.info(
            "Preserving provider UV mapping for baked PBR fidelity",
            extra={
                "event": "blender_provider_uv_preserved",
                "object_name": mesh_object.name,
                "uv_layer_count": len(mesh_object.data.uv_layers),
            },
        )
        return
    _smart_uv_unwrap(mesh_object)


def _export_glb(output_path: Path, zone_objects: Sequence[Any]) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    for zone_object in zone_objects:
        zone_object.hide_set(False)
        zone_object.select_set(True)
    bpy.context.view_layer.objects.active = zone_objects[0]
    result = bpy.ops.export_scene.gltf(
        filepath=str(output_path),
        export_format="GLB",
        use_selection=True,
        export_apply=True,
        export_yup=True,
        export_texcoords=True,
        export_normals=True,
        export_materials="EXPORT",
    )
    if "FINISHED" not in result:
        raise RuntimeError("Blender GLB export did not finish successfully")
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError("Blender did not create a non-empty output GLB")


def process_glb(
    input_path: Path,
    output_path: Path,
    leg_height_ratio: float,
    target_triangles: int = DEFAULT_TARGET_TRIANGLES,
) -> None:
    """Execute the complete scene transformation inside Blender."""

    _require_blender_runtime()
    resolved_input = input_path.expanduser().resolve()
    resolved_output = output_path.expanduser().resolve()
    if not resolved_input.is_file():
        raise FileNotFoundError(
            "input GLB does not exist: {0}".format(resolved_input)
        )
    if resolved_input.suffix.lower() != ".glb":
        raise ValueError("input file must use the .glb extension")
    if resolved_output.suffix.lower() != ".glb":
        raise ValueError("output file must use the .glb extension")
    if resolved_input == resolved_output:
        raise ValueError("input and output GLB paths must be different")
    resolved_output.parent.mkdir(parents=True, exist_ok=True)

    _clear_scene()
    import_result = bpy.ops.import_scene.gltf(filepath=str(resolved_input))
    if "FINISHED" not in import_result:
        raise RuntimeError("Blender failed to import the input GLB")

    source = _join_imported_meshes()
    zones = _split_into_zones(source, leg_height_ratio)
    _normalize_zones(zones)
    _decimate_zones(zones, target_triangles)
    for zone_object in zones:
        _ensure_uv_mapping(zone_object)
    _export_glb(resolved_output, zones)

    LOGGER.info(
        "Blender zoning pipeline completed",
        extra={
            "event": "blender_zoning_completed",
            "input_path": str(resolved_input),
            "output_path": str(resolved_output),
            "zone_count": len(zones),
        },
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    arguments = parse_arguments(argv)
    process_glb(
        input_path=arguments.input_path,
        output_path=arguments.output_path,
        leg_height_ratio=arguments.leg_ratio,
        target_triangles=arguments.target_triangles,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
