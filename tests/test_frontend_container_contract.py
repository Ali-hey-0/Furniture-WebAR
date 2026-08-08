import json
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_ROOT = PROJECT_ROOT / "frontend"


def test_frontend_manifest_and_lockfile_are_synchronized() -> None:
    manifest = json.loads(
        (FRONTEND_ROOT / "package.json").read_text(encoding="utf-8")
    )
    lockfile = json.loads(
        (FRONTEND_ROOT / "package-lock.json").read_text(encoding="utf-8")
    )

    locked_root = lockfile["packages"][""]
    assert locked_root["dependencies"] == manifest["dependencies"]
    assert locked_root["devDependencies"] == manifest["devDependencies"]
    assert "next" in manifest["dependencies"]
    assert lockfile["packages"]["node_modules/next"]["bin"] == {
        "next": "dist/bin/next"
    }


def test_frontend_lockfile_uses_the_canonical_npm_registry() -> None:
    lockfile = json.loads(
        (FRONTEND_ROOT / "package-lock.json").read_text(encoding="utf-8")
    )
    resolved_urls = [
        package["resolved"]
        for package in lockfile["packages"].values()
        if isinstance(package, dict) and "resolved" in package
    ]

    assert resolved_urls
    assert all(
        url.startswith("https://registry.npmjs.org/")
        for url in resolved_urls
    )


def test_frontend_dockerfile_preserves_postinstall_and_next_contract() -> None:
    dockerfile = (PROJECT_ROOT / "Dockerfile.frontend").read_text(
        encoding="utf-8"
    )

    copy_scripts = dockerfile.index("COPY frontend/scripts ./scripts")
    npm_ci = dockerfile.index("npm ci --include=dev")
    assert copy_scripts < npm_ci
    assert "NPM_CONFIG_BIN_LINKS=true" in dockerfile
    assert "node_modules/next/dist/bin/next" in dockerfile
    assert "RUN node ./node_modules/next/dist/bin/next build" in dockerfile
    assert "RUN ./node_modules/.bin/next build" not in dockerfile


def test_setup_server_does_not_reapply_failed_dns_to_docker() -> None:
    setup_script = (PROJECT_ROOT / "setup_server.sh").read_text(
        encoding="utf-8"
    )

    assert "CUSTOM_DNS_ACTIVE=false" in setup_script
    assert 'payload.pop("dns", None)' in setup_script
    assert "Keeping provider-managed /etc/resolv.conf unchanged" in setup_script
    assert (
        "ln -sfn /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf"
        not in setup_script
    )
    assert "Frontend lock contract ready" in setup_script
    assert "build --pull frontend" in setup_script
    assert "ufw allow 'Nginx Full'" not in setup_script
    assert "ufw allow 80/tcp" in setup_script
    assert "ufw allow 443/tcp" in setup_script


def test_production_example_targets_the_new_liara_bucket() -> None:
    example = (PROJECT_ROOT / ".env.production.example").read_text(
        encoding="utf-8"
    )

    assert "S3_BUCKET_NAME=arcore-assets-test" in example
    assert (
        "PUBLIC_CDN_URL="
        "https://arcore-assets-test.storage.c2.liara.site"
    ) in example
    assert "S3_ACCESS_KEY=CHANGE_ME" in example
    assert "S3_SECRET_KEY=CHANGE_ME" in example
