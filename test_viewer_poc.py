"""Integration and semantic checks for the isolated Three.js viewer."""

import mimetypes
import sys
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import List, Tuple

import numpy as np
import pytest
from PIL import Image


PROJECT_ROOT = Path(__file__).resolve().parent
VIEWER_ROOT = PROJECT_ROOT / "viewer_poc"
if str(VIEWER_ROOT) not in sys.path:
    sys.path.insert(0, str(VIEWER_ROOT))

from mock_assets import ASSET_PRESETS, generate_mock_assets  # noqa: E402
from server import ViewerServer, register_web_mime_types  # noqa: E402


class ScriptInventoryParser(HTMLParser):
    def __init__(self) -> None:
        HTMLParser.__init__(self)
        self.script_types = []  # type: List[str]
        self.importmap_content = ""
        self._inside_importmap = False

    def handle_starttag(
        self, tag: str, attrs: List[Tuple[str, object]]
    ) -> None:
        if tag != "script":
            return
        attributes = dict(attrs)  # type: Dict[str, object]
        script_type = str(attributes.get("type", ""))
        self.script_types.append(script_type)
        self._inside_importmap = script_type == "importmap"

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._inside_importmap = False

    def handle_data(self, data: str) -> None:
        if self._inside_importmap:
            self.importmap_content += data


def _read_url(url: str) -> Tuple[int, str, bytes]:
    with urllib.request.urlopen(url, timeout=5.0) as response:
        return (
            int(response.status),
            str(response.headers.get_content_type()),
            response.read(),
        )


def test_mock_assets_generates_valid_rgb_pbr_pngs(tmp_path: Path) -> None:
    generated = generate_mock_assets(tmp_path / "assets", size=64)

    assert len(generated) == len(ASSET_PRESETS) * 3
    assert all(path.is_file() for path in generated)
    for asset_path in generated:
        with Image.open(str(asset_path)) as image:
            image.load()
            assert image.mode == "RGB"
            assert image.size == (64, 64)
            pixels = np.asarray(image)
            assert pixels.shape == (64, 64, 3)
            assert pixels.dtype == np.uint8
            if asset_path.name.endswith("_normal.png"):
                assert float(np.mean(pixels[:, :, 2])) > 180.0
            if asset_path.name.endswith("_orm.png"):
                # R=AO, G=roughness, B=metallic.
                assert float(np.mean(pixels[:, :, 0])) > 180.0
                assert float(np.mean(pixels[:, :, 1])) > 80.0


@pytest.fixture
def viewer_assets() -> List[Path]:
    return generate_mock_assets(VIEWER_ROOT / "assets", size=128)


def test_server_serves_index_and_texture_assets(
    viewer_assets: List[Path],
) -> None:
    with ViewerServer(port=0, directory=VIEWER_ROOT) as server:
        index_status, index_type, index_body = _read_url(
            "{0}/index.html".format(server.base_url)
        )
        texture_status, texture_type, texture_body = _read_url(
            "{0}/assets/{1}".format(
                server.base_url, viewer_assets[0].name
            )
        )
        assert server.is_running

    assert not server.is_running
    assert index_status == 200
    assert index_type == "text/html"
    assert b"Furniture PBR Swap Testbed" in index_body
    assert texture_status == 200
    assert texture_type == "image/png"
    assert len(texture_body) > 100


def test_server_registers_webgl_asset_mime_types(tmp_path: Path) -> None:
    register_web_mime_types()
    expected_types = {
        ".wasm": "application/wasm",
        ".glb": "model/gltf-binary",
        ".js": "text/javascript",
        ".mjs": "text/javascript",
        ".ktx2": "image/ktx2",
    }
    for extension, expected_type in expected_types.items():
        assert mimetypes.guess_type("asset{0}".format(extension))[0] == expected_type

    (tmp_path / "module.js").write_text(
        "export const ready = true;", encoding="utf-8"
    )
    (tmp_path / "model.glb").write_bytes(b"glTF")
    with ViewerServer(port=0, directory=tmp_path) as server:
        _, javascript_type, _ = _read_url(
            "{0}/module.js".format(server.base_url)
        )
        _, glb_type, _ = _read_url("{0}/model.glb".format(server.base_url))
    assert javascript_type == "text/javascript"
    assert glb_type == "model/gltf-binary"


def test_index_uses_es_modules_and_three_r160_or_newer() -> None:
    html = (VIEWER_ROOT / "index.html").read_text(encoding="utf-8")
    parser = ScriptInventoryParser()
    parser.feed(html)

    assert "importmap" in parser.script_types
    assert "module" in parser.script_types
    assert '"three"' in parser.importmap_content
    assert "three@0.164.1" in parser.importmap_content


def test_index_contains_required_scene_and_pbr_channel_semantics() -> None:
    html = (VIEWER_ROOT / "index.html").read_text(encoding="utf-8")

    required_fragments = [
        "new THREE.PerspectiveCamera",
        "new THREE.WebGLRenderer",
        "THREE.ACESFilmicToneMapping",
        "THREE.SRGBColorSpace",
        "new THREE.DirectionalLight",
        "new THREE.AmbientLight",
        'zoneBody.name = "zone_body"',
        'zoneLegs.name = "zone_legs"',
        "new THREE.MeshStandardMaterial",
        "material.map = albedoTexture",
        "material.normalMap = normalTexture",
        "material.aoMap = ormTexture",
        "material.roughnessMap = ormTexture",
        "material.metalnessMap = ormTexture",
        "ormTexture.channel = 0",
    ]
    for fragment in required_fragments:
        assert fragment in html


def test_swap_benchmark_reuses_materials_and_times_gpu_initialization() -> None:
    html = (VIEWER_ROOT / "index.html").read_text(encoding="utf-8")
    function_start = html.index("async function swapMaterialZone")
    function_end = html.index("window.swapMaterialZone", function_start)
    swap_function = html[function_start:function_end]

    assert "performance.now()" in swap_function
    assert swap_function.count("renderer.initTexture(") == 3
    assert ".needsUpdate = true" in swap_function
    assert "new THREE.MeshStandardMaterial" not in swap_function
    assert "material.needsUpdate" not in swap_function
    assert "return elapsedMilliseconds" in swap_function


def test_viewer_server_rejects_invalid_configuration(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="port"):
        ViewerServer(port=70000, directory=VIEWER_ROOT)
    with pytest.raises(ValueError, match="does not exist"):
        ViewerServer(port=0, directory=tmp_path / "missing")
