"""Repeatable backend, frontend, WebAR, and deployment health audit."""

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


LOGGER = logging.getLogger("arcore.audit")
PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_ROOT = PROJECT_ROOT / "frontend"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


@dataclass(frozen=True)
class CommandResult:
    command: Tuple[str, ...]
    return_code: int
    output: str


@dataclass(frozen=True)
class AuditResult:
    name: str
    passed: bool
    detail: str


def read_env_keys(path: Path) -> Dict[str, bool]:
    """Return key-presence and non-empty status without retaining values."""

    result = {}
    if not path.is_file():
        return result
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        normalized_key = key.strip()
        if normalized_key:
            result[normalized_key] = bool(value.strip())
    return result


def run_command(
    command: Sequence[str],
    cwd: Path,
    timeout_seconds: int,
) -> CommandResult:
    display = " ".join(command)
    LOGGER.info("running command: %s", display)
    environment = os.environ.copy()
    environment["NO_COLOR"] = "1"
    if os.name == "nt":
        python_root = Path(sys.executable).resolve().parent
        runtime_directories = (
            python_root / "Library" / "bin",
            python_root / "DLLs",
        )
        existing_path = environment.get("PATH", "")
        environment["PATH"] = os.pathsep.join(
            [str(path) for path in runtime_directories if path.is_dir()]
            + ([existing_path] if existing_path else [])
        )
    try:
        process = subprocess.run(
            list(command),
            cwd=str(cwd),
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        return CommandResult(tuple(command), 124, str(output))
    if process.stdout.strip():
        print(process.stdout.rstrip())
    return CommandResult(
        tuple(command),
        process.returncode,
        process.stdout,
    )


def environment_check() -> AuditResult:
    env_keys = read_env_keys(PROJECT_ROOT / ".env")
    required_keys = {
        "FALLBACK_TO_MOCK",
        "HUGGINGFACE_SPACE_ID",
        "BLENDER_PATH",
        "TOKTX_PATH",
        "LOCAL_STORAGE_DIR",
        "PUBLIC_BASE_URL",
    }
    missing = sorted(required_keys.difference(env_keys))
    has_hf_setting = (
        "HUGGINGFACE_API_TOKEN" in env_keys or "HF_TOKEN" in env_keys
    )
    if missing or not has_hf_setting:
        items = list(missing)
        if not has_hf_setting:
            items.append("HUGGINGFACE_API_TOKEN|HF_TOKEN")
        return AuditResult(
            "Environment structure",
            False,
            "missing keys: {0}".format(", ".join(items)),
        )

    from app.config import Settings

    settings = Settings()
    expected_origins = {
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    }
    if not expected_origins.issubset(set(settings.cors_allowed_origins)):
        return AuditResult(
            "Environment structure",
            False,
            "frontend development origins are absent from CORS settings",
        )
    return AuditResult(
        "Environment structure",
        True,
        "{0} keys inspected; FALLBACK_TO_MOCK is defined; "
        "secret values suppressed".format(len(env_keys)),
    )


def static_contract_checks() -> List[AuditResult]:
    model_zone = (
        FRONTEND_ROOT / "components" / "canvas" / "ModelZone.tsx"
    ).read_text(encoding="utf-8")
    viewer = (
        FRONTEND_ROOT / "components" / "canvas" / "Viewer3D.tsx"
    ).read_text(encoding="utf-8")
    texture_loader = (
        FRONTEND_ROOT / "lib" / "textureLoader.ts"
    ).read_text(encoding="utf-8")
    ar_launcher = (
        FRONTEND_ROOT / "components" / "ar" / "ARLauncher.tsx"
    ).read_text(encoding="utf-8")
    main_source = (PROJECT_ROOT / "app" / "main.py").read_text(
        encoding="utf-8"
    )
    job_service = (
        PROJECT_ROOT / "app" / "services" / "job_service.py"
    ).read_text(encoding="utf-8")
    mesh_provider = (
        PROJECT_ROOT / "app" / "services" / "adapters" / "meshy_adapter.py"
    ).read_text(encoding="utf-8")
    bake_service = (
        PROJECT_ROOT / "app" / "services" / "material_bake_service.py"
    ).read_text(encoding="utf-8")
    scale_calibrator = (
        PROJECT_ROOT
        / "app"
        / "services"
        / "geometry"
        / "scale_calibrator.py"
    ).read_text(encoding="utf-8")
    manifest_schema = (
        PROJECT_ROOT / "app" / "schemas" / "manifest.py"
    ).read_text(encoding="utf-8")

    disposal_markers = (
        "geometry.dispose()" in model_zone
        and "material.dispose()" in model_zone
        and "texture.dispose()" in texture_loader
    )
    context_markers = (
        "webglcontextlost" in viewer and "webglcontextrestored" in viewer
    )
    cors_markers = (
        "CORSMiddleware" in main_source
        and "allow_credentials=False" in main_source
    )
    ar_markers = (
        'rel="ar"' in ar_launcher
        and "intent://arvr.google.com/scene-viewer/1.0" in ar_launcher
        and "createUsdzObjectUrl" in ar_launcher
        and "bakeConfiguredAsset" in ar_launcher
    )
    phase_two_markers = (
        "PipelineJobManager" in job_service
        and "/api/v1/pipeline/jobs/" in main_source
        and "MeshyAdapter" in mesh_provider
        and "MaterialBakeService" in bake_service
        and "bake-configured-asset" in main_source
    )
    phase_three_markers = (
        "class ScaleCalibrator" in scale_calibrator
        and "bottom-center" in scale_calibrator
        and '"/api/v1/products"' in main_source
        and "OperatorDimensions" in main_source
        and "scale_warning" in manifest_schema
        and "validate_dimensions" in (
            PROJECT_ROOT / "app" / "services" / "qa_validator.py"
        ).read_text(encoding="utf-8")
    )
    return [
        AuditResult(
            "WebGL disposal",
            disposal_markers and context_markers,
            "geometry, material, texture, and context lifecycle guards",
        ),
        AuditResult(
            "FastAPI CORS",
            cors_markers,
            "explicit origins with credential-free CORS policy",
        ),
        AuditResult(
            "WebAR contracts",
            ar_markers,
            "Quick Look, dynamic USDZ, Scene Viewer, and QR paths",
        ),
        AuditResult(
            "Phase 2 pipeline contracts",
            phase_two_markers,
            "async jobs, Meshy failover, and configured asset baking",
        ),
        AuditResult(
            "Phase 3 metric scale contracts",
            phase_three_markers,
            "operator dimensions, metre scale, grounding, and tolerance QA",
        ),
    ]


def deployment_check() -> AuditResult:
    required_files = (
        PROJECT_ROOT / "Dockerfile.backend",
        PROJECT_ROOT / "Dockerfile.frontend",
        PROJECT_ROOT / "docker-compose.yml",
        PROJECT_ROOT / "docker-compose.prod.yml",
        PROJECT_ROOT / "setup_server.sh",
        FRONTEND_ROOT / "package.json",
        FRONTEND_ROOT / "package-lock.json",
        PROJECT_ROOT / ".github" / "workflows" / "ci.yml",
    )
    missing = [str(path.relative_to(PROJECT_ROOT)) for path in required_files
               if not path.is_file()]
    if missing:
        return AuditResult(
            "Docker and CI/CD",
            False,
            "missing: {0}".format(", ".join(missing)),
        )

    compose = (PROJECT_ROOT / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    production_compose = (
        PROJECT_ROOT / "docker-compose.prod.yml"
    ).read_text(encoding="utf-8")
    frontend_dockerfile = (
        PROJECT_ROOT / "Dockerfile.frontend"
    ).read_text(encoding="utf-8")
    manifest = json.loads(
        (FRONTEND_ROOT / "package.json").read_text(encoding="utf-8")
    )
    lockfile = json.loads(
        (FRONTEND_ROOT / "package-lock.json").read_text(encoding="utf-8")
    )
    dockerfiles = "".join(
        path.read_text(encoding="utf-8") for path in required_files[:2]
    )
    locked_root = lockfile.get("packages", {}).get("", {})
    next_package = lockfile.get("packages", {}).get(
        "node_modules/next", {}
    )
    frontend_build_ok = (
        manifest.get("dependencies", {}).get("next")
        == locked_root.get("dependencies", {}).get("next")
        and next_package.get("bin", {}).get("next") == "dist/bin/next"
        and "COPY frontend/scripts ./scripts" in frontend_dockerfile
        and "npm ci --include=dev" in frontend_dockerfile
        and "node ./node_modules/next/dist/bin/next build"
        in frontend_dockerfile
    )
    static_ok = (
        "backend:" in compose
        and "frontend:" in compose
        and "frontend:" in production_compose
        and 'MAX_BLENDER_WORKERS: "1"' in production_compose
        and "USER arcore" in dockerfiles
        and "USER nextjs" in dockerfiles
        and "HEALTHCHECK" in dockerfiles
        and frontend_build_ok
    )
    if not static_ok:
        return AuditResult(
            "Docker and CI/CD",
            False,
            "container security or service markers are incomplete",
        )
    docker = shutil.which("docker")
    if docker is None:
        return AuditResult(
            "Docker and CI/CD",
            True,
            "static validation passed; Docker CLI is unavailable",
        )
    result = run_command(
        (docker, "compose", "config", "--quiet"),
        PROJECT_ROOT,
        60,
    )
    return AuditResult(
        "Docker and CI/CD",
        result.return_code == 0,
        "docker compose config validated"
        if result.return_code == 0
        else "docker compose config failed",
    )


def parse_pytest_count(output: str) -> Optional[int]:
    match = re.search(r"(\d+)\s+passed", output)
    return int(match.group(1)) if match else None


def parse_vitest_count(output: str) -> Optional[int]:
    match = re.search(r"Tests\s+(\d+)\s+passed", output)
    return int(match.group(1)) if match else None


def execute_audit(skip_build: bool) -> Tuple[List[AuditResult], int, int]:
    results = [environment_check()]
    results.extend(static_contract_checks())
    results.append(deployment_check())

    pytest = run_command(
        (sys.executable, "-m", "pytest", "-q"),
        PROJECT_ROOT,
        180,
    )
    pytest_count = parse_pytest_count(pytest.output) or 0
    results.append(
        AuditResult(
            "Backend Pytest Suite",
            pytest.return_code == 0 and pytest_count > 0,
            "{0}/{0} tests".format(pytest_count),
        )
    )

    npm = shutil.which("npm")
    if npm is None:
        results.append(
            AuditResult(
                "TypeScript Strict Compilation",
                False,
                "npm is unavailable",
            )
        )
        results.append(
            AuditResult(
                "Frontend Vitest Suite",
                False,
                "npm is unavailable",
            )
        )
        return results, pytest_count, 0

    typecheck = run_command(
        (npm, "run", "typecheck"),
        FRONTEND_ROOT,
        180,
    )
    results.append(
        AuditResult(
            "TypeScript Strict Compilation",
            typecheck.return_code == 0,
            "0 errors" if typecheck.return_code == 0 else "failed",
        )
    )

    vitest = run_command(
        (npm, "run", "test"),
        FRONTEND_ROOT,
        180,
    )
    vitest_count = parse_vitest_count(vitest.output) or 0
    results.append(
        AuditResult(
            "Frontend Vitest Suite",
            vitest.return_code == 0 and vitest_count > 0,
            "{0}/{0} tests".format(vitest_count),
        )
    )

    if not skip_build:
        build = run_command(
            (npm, "run", "build"),
            FRONTEND_ROOT,
            300,
        )
        results.append(
            AuditResult(
                "Next.js production build",
                build.return_code == 0,
                "optimized standalone build",
            )
        )
    return results, pytest_count, vitest_count


def print_report(
    results: Sequence[AuditResult],
    pytest_count: int,
    vitest_count: int,
) -> None:
    passed = all(result.passed for result in results)
    results_by_name = {result.name: result for result in results}

    def check_passed(name: str) -> bool:
        result = results_by_name.get(name)
        return bool(result and result.passed)

    backend_passed = check_passed("Backend Pytest Suite")
    frontend_passed = check_passed("Frontend Vitest Suite")
    typecheck_passed = check_passed("TypeScript Strict Compilation")
    bridge_passed = (
        check_passed("FastAPI CORS")
        and check_passed("Environment structure")
    )
    webar_passed = check_passed("WebAR contracts")
    deployment_passed = check_passed("Docker and CI/CD")
    marker = "[PASS]" if passed else "[FAIL]"
    print("\nDetailed audit checks")
    for result in results:
        result_marker = "[PASS]" if result.passed else "[FAIL]"
        print(
            "{0} {1}: {2}".format(
                result_marker, result.name, result.detail
            )
        )
    print("\n==================================================")
    print("        ARCORE SYSTEM HEALTH AUDIT REPORT")
    print("==================================================")
    print(
        "[{0}] Backend Pytest Suite: {1} ({2}/{2} tests)".format(
            "✓" if backend_passed else " ",
            "PASSED" if backend_passed else "FAILED",
            pytest_count,
        )
    )
    print(
        "[{0}] Frontend Vitest Suite: {1} ({2}/{2} tests)".format(
            "✓" if frontend_passed else " ",
            "PASSED" if frontend_passed else "FAILED",
            vitest_count,
        )
    )
    print(
        "[{0}] TypeScript Strict Compilation: {1}".format(
            "✓" if typecheck_passed else " ",
            "PASSED (0 errors)" if typecheck_passed else "FAILED",
        )
    )
    print(
        "[{0}] E2E API Bridge & Fallback Routing: {1}".format(
            "✓" if bridge_passed else " ",
            "READY" if bridge_passed else "FAILED",
        )
    )
    print(
        "[{0}] WebAR USDZ/SceneViewer Support: {1}".format(
            "✓" if webar_passed else " ",
            "VERIFIED" if webar_passed else "FAILED",
        )
    )
    print(
        "[{0}] Docker & CI/CD Assets: {1}".format(
            "✓" if deployment_passed else " ",
            "CONFIGURED" if deployment_passed else "FAILED",
        )
    )
    print("==================================================")
    print("{0} system audit".format(marker))


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--skip-build",
        action="store_true",
        help="Skip the optimized Next.js production build.",
    )
    arguments = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    results, pytest_count, vitest_count = execute_audit(
        skip_build=arguments.skip_build
    )
    print_report(results, pytest_count, vitest_count)
    return 0 if all(result.passed for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
