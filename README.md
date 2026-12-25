# ARCore Source Code

<div align="center">

**Turn furniture photos or short videos into configurable, measurable 3D assets and preview them in augmented reality.**

[![CI](https://github.com/Ali-hey-0/ARCore-Source-Code/actions/workflows/ci.yml/badge.svg)](https://github.com/Ali-hey-0/ARCore-Source-Code/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.9-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

[Quick Start](#quick-start) · [Features](#key-features) · [Architecture](#architecture) · [API](#api-overview) · [Deployment](#production-deployment) · [Documentation](#documentation)

</div>

---

## Why ARCore Source Code?

Furniture ecommerce becomes much more useful when customers can inspect a product at true physical scale, customize it, and place it in their own room before buying.

This repository is an end-to-end WebAR platform for that workflow:

1. Upload a product image, multiple product views, or a short video.
2. Generate a GLB 3D model through a provider pipeline.
3. Apply real-world dimensions and a floor-pivot calibration.
4. Zone and optimize the mesh, textures, and PBR materials.
5. Publish a validated manifest and compatible GLB/USDZ assets.
6. Share a QR code for desktop-to-mobile handoff.
7. Launch Android AR, Apple Quick Look, or a compatible marker/360-degree fallback.

The result is not only a 3D viewer: it is a complete asset pipeline with provenance, quality gates, storage, asynchronous jobs, material baking, and AR delivery.

---

## Key Features

### Image, Multiview, and Video Reconstruction

- JPG, JPEG, JFIF, PNG, and WebP image inputs
- Up to eight source images
- Native front/left/back/right view ordering
- MP4 and WebM video keyframe extraction
- Sharpness and visual-diversity scoring for selected frames
- Configurable provider fallback chain

### Provider and Offline Resilience

The geometry pipeline prefers commercial providers and retains a safe offline path:

```text
Tripo3D -> Meshy -> Hugging Face -> Local furniture fallback
```

Every manifest identifies whether the geometry came from a provider or the fallback. Provider credentials are never included in returned provenance.

### True Metric Scale and QA

- Operator dimensions accepted in centimetres
- Independent X, Y, and Z scaling
- GLB ground plane normalized to `Y = 0`
- Bottom-centre scene pivot for stable floor placement
- Final measured dimensions and per-axis variance in the manifest
- Default 5% scale warning tolerance
- Hard geometry, texture, and payload validation before publishing

### PBR Material Configuration

- Body and legs modeled as separate material zones
- Albedo, normal, and ORM texture maps
- Local material presets
- Live desktop material customization
- Server-side configured-asset baking
- Content-addressed baked GLB, USDZ, and manifest outputs
- KTX2/UASTC support with explicit PNG fallback detection

### Cross-Device WebAR

| Runtime | Device | Experience |
| --- | --- | --- |
| Google Scene Viewer | ARCore-compatible Android | Native floor placement with calibrated GLB |
| Apple Quick Look | iPhone and iPad | Native USDZ placement |
| AR.js 3.4.8 | Camera-capable modern browsers | Printed Hiro marker fallback |
| `<model-viewer>`-style 3D | Any compatible modern browser | Touch-controlled 360-degree inspection |

AR routes:

- `/ar/{model_id}`
- `/ar/{model_id}/marker`
- `/ar/marker`

The marker mode uses an 18 cm Hiro marker and never silently changes backend dimensions.

### Production-Oriented Pipeline

- FastAPI backend with OpenAPI documentation
- Next.js 16 / React 19 configurator
- Asynchronous in-memory jobs with polling and TTL
- S3-compatible object storage support
- Local storage fallback
- Private authenticated Blender worker
- USDZ export
- QR handoff
- Docker and Docker Compose deployment
- Read-only containers and resource limits
- GitHub Actions CI

---

## Architecture

```mermaid
flowchart LR
    U[Image / Views / Video] --> F[Next.js Configurator]
    F -->|Multipart upload| A[FastAPI API]
    A --> J[Async job manager]
    J --> G[Geometry providers]
    G -->|GLB| S[Scale calibration]
    S --> B[Private Blender worker]
    B --> T[PBR texture extraction]
    T --> Q[Geometry, texture & payload QA]
    Q -->|Validated assets| O[S3-compatible storage / local storage]
    O --> M[Configurator manifest]
    M --> F
    F -->|GLB| SV[Android Scene Viewer]
    F -->|USDZ| QL[Apple Quick Look]
    F -->|GLB + camera| AR[AR.js marker fallback]
```

### Repository Layout

```text
app/
  main.py                 FastAPI routes and application lifecycle
  config.py               Environment-backed settings
  schemas/                Pydantic API contracts
  services/
    pipeline_orchestrator.py
    geometry_service.py
    media_service.py
    scale_calibrator.py
    blender_service.py
    ar_export_service.py
    texture_service.py
    material_bake_service.py
    qa_validator.py
    storage_service.py
    job_service.py

frontend/
  app/                    Next.js pages and API proxies
  components/             3D viewer, AR launchers, material UI
  lib/                    API client and manifest parsing
  store/                  Zustand configurator state
  tests/                  Vitest and React Testing Library coverage

scripts/                  Benchmarking and local OAT utilities
docs/                     Deployment and compatibility runbooks
tests/                    Backend pytest suite
viewer_poc/               Standalone viewer proof-of-concept
benchmark/                Example furniture benchmark CSV
```

---

## Quick Start

### Primitives

- Docker Engine with Compose v2
- **Or** Python 3.9 and Node.js 20+
- Blender 4.2+ for production zoning/USDZ work
- Optional: `toktx` and `basisu` for native KTX2 compression
- Optional: Tripo3D, Meshy, or Hugging Face credentials

### Option A: Docker Compose

```bash
cp .env.example .env
# Edit .env and add provider credentials where needed.

docker compose up --build
```

Open:

- Frontend: <http://localhost:3000>
- Backend: <http://localhost:8000>
- OpenAPI: <http://localhost:8000/docs>
- Gateway: <http://localhost>

Docker is also the safest way to exercise the complete frontend/backend integration. The backend can start with fallback mode and does not require provider credentials for a local demo.

### Option B: Run Locally

Create a Python virtual environment:

```bash
python3.9 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

Copy an environment template and add credentials:

```bash
cp .env.example .env
```

Start the backend:

```bash
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Start the frontend in a second terminal:

```bash
cd frontend
npm ci
npm run dev
```

For a one-product local or OAT test, see [docs/LOCAL_DRY_RUN.md](docs/LOCAL_DRY_RUN.md).

---

## Configuration

Provider and infrastructure settings are loaded by `app/config.py` from environment variables or `.env`.

### Geometry Providers

```dotenv
TRIPO3D_API_KEY=
TRIPO3D_MODEL_VERSION=P1-20260311
TRIPO3D_FACE_LIMIT=20000
TRIPO3D_TEXTURE_QUALITY=extreme

MESHY_API_KEY=
MESHY_MODEL=latest

HUGGINGFACE_API_TOKEN=
HUGGINGFACE_SPACE_ID=stabilityai/TripoSR
```

Provider requests consume external service credits. For free or zero-cost local testing, enable the configured fallback:

```dotenv
FALLBACK_TO_MOCK=true
```

Fallback geometry is valid and clearly identified in the manifest with `geometry_provenance.fallback_used: true`. It must not be presented as a generated real-SKU result.

### Object Storage

The storage service supports local disk and S3-compatible providers:

```dotenv
STORAGE_BACKEND=s3
S3_ENDPOINT_URL=https://storage.example.com
S3_ACCESS_KEY_ID=
S3_SECRET_ACCESS_KEY=
S3_BUCKET_NAME=arcore-assets
S3_PUBLIC_BASE_URL=https://assets.example.com
S3_REGION=auto
S3_ADDRESSING_STYLE=virtual
```

For local development:

```dotenv
STORAGE_BACKEND=local
LOCAL_STORAGE_DIR=app/storage
LOCAL_STORAGE_BASE_URL=http://localhost:8000/static
```

Never expose `S3_*`, Tripo, Meshy, Hugging Face, or worker credentials through `NEXT_PUBLIC_*` variables.

### Physical Scale

```dotenv
REQUIRE_OPERATOR_DIMENSIONS=false
QA_SCALE_TOLERANCE_RATIO=0.05
```

When supplied, dimensions use this contract:

```json
{
  "length": 220,
  "width": 128,
  "height": 94,
  "unit": "cm"
}
```

- `length` maps to width/X
- `height` maps to height/Y
- `width` maps to depth/Z

Set `REQUIRE_OPERATOR_DIMENSIONS=true` when a successful production manifest must always contain audited physical measurements.

### WebAR Origins

```dotenv
CORS_ALLOWED_ORIGINS=https://ar.example.com
AR_BAKE_ALLOWED_ASSET_ORIGINS=https://ar.example.com,https://assets.example.com
NEXT_PUBLIC_MOBILE_VIEWER_ORIGIN=https://ar.example.com
NEXT_PUBLIC_ASSET_URL=https://assets.example.com
NEXT_PUBLIC_API_URL=https://api.example.com
```

WebAR requires HTTPS for practical phone deployment. Native AR behavior also depends on device support, so the application provides a browser fallback instead of falsely claiming universal AR compatibility.

---

## API Overview

FastAPI automatically publishes interactive documentation at `/docs`.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Readiness and health check |
| `POST` | `/api/v1/pipeline/process` | Submit image, views, or video |
| `POST` | `/api/v1/pipeline/process?sync=true` | Inline pipeline result |
| `GET` | `/api/v1/pipeline/jobs/{job_id}` | Poll asynchronous job status |
| `GET` | `/api/v1/pipeline/manifests/{model_id}` | Retrieve a manifest |
| `GET` | `/api/v1/products` | List stored QA-approved models |
| `POST` | `/api/v1/ar/bake-configured-asset` | Bake selected zone materials |
| `POST` | `/api/v1/ar/export-usdz` | Convert a GLB to USDZ |
| `POST` | `/api/v1/geometry/generate` | Provider image-to-GLB endpoint |
| `POST` | `/api/v1/geometry/process-zones` | Blender zoning endpoint |
| `POST` | `/api/v1/textures/compress` | Compress or validate PBR maps |
| `GET` | `/api/v1/assets/{asset_key}` | Authenticated range-enabled asset proxy |

### Async Pipeline

By default, pipeline submission returns `202 Accepted`:

```http
POST /api/v1/pipeline/process
Content-Type: multipart/form-data
```

Example response:

```json
{
  "job_id": "job_<32 hex characters>",
  "status": "processing",
  "created_at": "2026-01-01T00:00:00Z"
}
```

Poll:

```http
GET /api/v1/pipeline/jobs/job_<32 hex characters>
```

A completed job includes a validated configurator manifest. Use `?sync=true` for one-shot operator/admin integrations.

### Manifest Shape

```json
{
  "model_id": "model-id",
  "geometry_url": "https://assets.example.com/models/model-id.glb",
  "usdz_url": "https://assets.example.com/models/model-id.usdz",
  "dimensions": {
    "width_m": 2.2,
    "height_m": 0.94,
    "depth_m": 1.28
  },
  "material_mode": "external_maps",
  "zones": {
    "zone_body": {
      "albedo_url": "https://...",
      "normal_url": "https://...",
      "orm_url": "https://..."
    }
  },
  "payload_size_mb": 4.21,
  "qa_passed": true,
  "qa_status": "passed"
}
```

The body zone is mandatory. The optional legs zone is supported by the geometry and material tooling.

---

## Development

### Backend Tests

```bash
python -m pytest -q
python -m compileall -q app scripts calibrate_a4.py pbr_pipeline.py
ruff check app scripts tests calibrate_a4.py pbr_pipeline.py
```

### Frontend Tests

```bash
cd frontend
npm ci
npm run typecheck
npm run test
npm run build
```

### CI

GitHub Actions runs:

- Python 3.9 syntax verification
- Ruff lint
- Backend pytest suite
- TypeScript strict checking
- Frontend Vitest suite
- Optimized Next.js build

---

## Production Deployment

Two Compose profiles are included:

- `docker-compose.yml` for local development
- `docker-compose.prod.yml` for a hardened production topology

The production profile includes:

- FastAPI backend
- Next.js frontend
- Private Blender worker
- Nginx TLS routing
- S3-compatible asset storage
- Read-only containers
- Resource limits
- Health checks

For a Liara VPS or S3-compatible deployment, copy the production template:

```bash
cp .env.production.example .env.production
chmod 600 .env.production
docker compose --env-file .env.production \
  -f docker-compose.prod.yml up -d --build
```

Follow [docs/LIARA_OAT_DEPLOYMENT.md](docs/LIARA_OAT_DEPLOYMENT.md) for the complete VPS, DNS, certificate, object-storage, and acceptance-testing runbook.

Before a public launch, validate:

- Correct GLB and USDZ MIME types
- Asset CORS and HTTPS delivery
- Camera permissions and HTTPS
- One ARCore Android device
- One iPhone or iPad
- Printed 18 cm marker on A4 at 100% scale
- Real physical SKU dimensions
- 10-20 representative furniture benchmarks

---

## Benchmarks and OAT

Copy the example benchmark sheet:

```bash
cp benchmark/skus.example.csv benchmark/skus.csv
python3 scripts/benchmark_skus.py \
  --csv benchmark/skus.csv \
  --api-url https://api.example.com
```

The benchmark runner is deliberately sequential so it respects single-concurrency Blender workers. It writes JSON and CSV evidence under `reports/`.

Useful acceptance gates include:

- End-to-end success rate
- QA pass rate
- Provider success without fallback
- Payload size
- Unique model IDs
- Asset reachability
- MIME/CORS correctness
- Measured physical scale
- Mobile placement accuracy

Additional guidance:

- [docs/OAT_PHOTOGRAPHY_PROTOCOL_FA.md](docs/OAT_PHOTOGRAPHY_PROTOCOL_FA.md)
- [docs/WEBAR_COMPATIBILITY_FALLBACK.md](docs/WEBAR_COMPATIBILITY_FALLBACK.md)

---

## Known Limitations

This project is a strong MVP and research platform, but it should not yet be advertised as a measurement-certified production system.

- AI-generated geometry may need human geometry review.
- Provider PBR textures are subject to reconstruction quality.
- Operator or CAD dimensions are required for audited 1:1 placement.
- Marker AR is not environment-meshing or occlusion-aware AR.
- Marker accuracy depends on print scale, camera calibration, lighting, and marker visibility.
- The current job registry is process-local; horizontal scaling requires Redis/PostgreSQL or a durable queue.
- Docker currently supports one Blender worker because the reference topology is constrained to one concurrency slot.
- Authentication, multi-tenancy, billing, moderation, analytics, and asset lifecycle management are not complete catalog products.
- No provider or S3 credentials are bundled with the repository.

---

## Documentation

- [Local dry-run guide](docs/LOCAL_DRY_RUN.md)
- [Liara OAT production deployment](docs/LIARA_OAT_DEPLOYMENT.md)
- [WebAR compatibility and fallbacks](docs/WEBAR_COMPATIBILITY_FALLBACK.md)
- [Persian photography protocol](docs/OAT_PHOTOGRAPHY_PROTOCOL_FA.md)
- [Phase 2 and scale implementation report](report.md)

---

## Contributing

Contributions are welcome. Good starting areas include:

- Better geometry reconstruction and topology
- Provider adapter resilience
- Durable distributed job storage
- Authentication and multi-user catalogs
- Automated visual and physical-scale benchmarks
- Additional PBR presets
- iOS and Android device matrix automation
- Accessibility improvements
- Documentation and translations

Before submitting a pull request:

1. Keep the UI and manifest changes backward-compatible.
2. Update Pydantic and TypeScript contracts together.
3. Add focused backend or frontend tests.
4. Run the relevant CI commands locally.
5. Never commit API keys or storage credentials.

## Security

Do not publish `.env`, `.env.production`, access keys, provider tokens, or worker secrets. Provider, asset-storage, and worker credentials should remain server-side.

If you discover a security issue, report it privately to the repository owner instead of opening a public issue.

---

<div align="center">

**Built for furniture catalogs that need faster 3D production, customizable materials, and real-world AR placement.**

</div>
