from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_blender_runtime_installs_user_management_tools_before_user_creation() -> None:
    dockerfile = (PROJECT_ROOT / "Dockerfile.blender-worker").read_text(
        encoding="utf-8"
    )

    install_start = dockerfile.index("apt-get install")
    user_creation = dockerfile.index("groupadd --system")
    install_block = dockerfile[install_start:user_creation]
    assert "passwd" in install_block
    assert "groupadd --system --gid 10002 blender" in dockerfile
    assert "useradd --system --uid 10002" in dockerfile


def test_blender_worker_is_single_concurrency_and_non_root() -> None:
    dockerfile = (PROJECT_ROOT / "Dockerfile.blender-worker").read_text(
        encoding="utf-8"
    )

    assert "MAX_BLENDER_WORKERS=1" in dockerfile
    assert "USER blender" in dockerfile
    assert "/usr/sbin" in dockerfile
