<div align="center">

# ARCore Source Code

### From furniture photos to measurable, customizable 3D products—and augmented reality.

[![CI](https://github.com/Ali-hey-0/ARCore-Source-Code/actions/workflows/ci.yml/badge.svg)](https://github.com/Ali-hey-0/ARCore-Source-Code/actions/workflows/ci.yml)
[![Stars](https://img.shields.io/github/stars/Ali-hey-0/ARCore-Source-Code?style=social)](https://github.com/Ali-hey-0/ARCore-Source-Code/stargazers)
[![Python](https://img.shields.io/badge/Python-3.9-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)](https://nextjs.org/)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/compose/)

**A complete, self-hostable WebAR pipeline for furniture catalogs.**

<a href="#quick-start">
  <img src="https://img.shields.io/badge/Get%20Started-Docker-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Get started with Docker">
</a>
<a href="#features">
  <img src="https://img.shields.io/badge/Explore-Features-1F6FEB?style=for-the-badge" alt="Explore features">
</a>
<a href="#api">
  <img src="https://img.shields.io/badge/View-API-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="View API">
</a>

</div>

> Upload a product photo or video, generate and calibrate a 3D asset, customize PBR materials, validate its quality, and share it on Android or iOS.

## 🧭 Navigation

| [Get started](#quick-start) | [Features](#features) | [Architecture](#how-it-works) | [API](#api) | [Deployment](#production-deployment) |
|:---:|:---:|:---:|:---:|:---:|
| Run locally in minutes | See what you can build | Understand the pipeline | Integrate endpoints | Ship to a server |

## ✨ What can you build?

<table>
<tr>
<td width="50%"><b>🛋️ Ecommerce configurator</b><br>Let shoppers rotate a product and compare materials before purchase.</td>
<td width="50%"><b>📏 True-scale room preview</b><br>Place calibrated furniture in a real room on Android or iOS.</td>
</tr>
<tr>
<td><b>🎨 PBR material studio</b><br>Switch body and leg finishes and bake downloadable assets.</td>
<td><b>🏭 3D production workflow</b><br>Turn photos or videos into reviewed, measurable catalog assets.</td>
</tr>
<tr>
<td><b>📱 Cross-device delivery</b><br>Use native AR, a 360-degree viewer, or a printed marker fallback.</td>
<td><b>✅ Physical validation</b><br>Run QA and acceptance tests against real SKU dimensions.</td>
</tr>
</table>

## Why this project?

Furniture shopping becomes more useful when customers can inspect a product at physical scale and place it in their own space before buying.

This repository combines the entire workflow in one platform:

| Stage | What the project does |
| --- | --- |
| Upload | Accepts images, multiple front/left/back/right views, or MP4/WebM video |
| Reconstruct | Runs a provider chain or a clearly identified local fallback |
| Calibrate | Applies operator dimensions and normalizes the model to a floor pivot |
| Configure | Splits body and legs into material zones and bakes PBR textures |
| Validate | Checks geometry, textures, payload size, dimensions, and asset MIME types |
| Deliver | Publishes GLB/USDZ assets and an Android, iOS, or marker fallback link |

## 🧩 Features

### 3D reconstruction

- JPG, JPEG, JFIF, PNG, and WebP inputs
- Up to eight source images
- Native front/left/back/right view ordering
- MP4 and WebM keyframe extraction
- Sharpness and visual-diversity frame selection
- Configurable provider fallback chain

### Production-ready asset pipeline

- FastAPI backend with interactive OpenAPI documentation
- Next.js 16 / React 19 configurator
- Asynchronous jobs with polling and TTL
- S3-compatible or local object storage
- Private Blender worker for zoning and USDZ export
- Content-addressed baked GLB, USDZ, and manifest outputs
- PBR albedo, normal, and ORM textures
- KTX2/UASTC support with explicit PNG fallback detection

### Measured, validated placement

- Operator dimensions in centimetres
- Independent X, Y, and Z scaling
- Bottom-centre scene pivot with the floor at `Y = 0`
- Final measured dimensions and per-axis variance in the manifest
- Default 5% scale warning tolerance
- Geometry, texture, and payload quality gates before publishing

### Progressive WebAR

| Runtime | Device | Experience |
| --- | --- | --- |
| Google Scene Viewer | ARCore-compatible Android | Native, calibrated floor placement |
| Apple Quick Look | iPhone and iPad | Native USDZ placement |
| `<model-viewer>` | Modern browsers | Touch-controlled 360-degree inspection |
| AR.js marker mode | Camera-capable browsers | Printed Hiro marker fallback |

The platform gracefully falls back instead of falsely claiming that every phone supports native AR.

## 🔄 How It Works

```mermaid
flowchart LR
    classDef input fill:#dbeafe,stroke:#2563eb,color:#1e3a5f
    classDef process fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef output fill:#dcfce7,stroke:#16a34a,color:#14532d
    U[Photo / Views / Video] --> F[Next.js Configurator]
    F -->|Upload| A[FastAPI API]
    A --> J[Async job]
    J --> G[Provider or local pipeline]
    G -->|GLB| C[Scale calibration]
    C --> B[Private Blender worker]
    B --> P[PBR material baking]
    P --> Q[Geometry & payload QA]
    Q --> S[Local or S3-compatible storage]
    S --> M[Validated manifest]
    M --> AR[Android / iOS / 360 / Marker]

    class U,F input
    class A,J,G,C,B,P,Q,S,M process
    class AR output
```

### Provider chain

```text
Tripo3D -> Meshy -> Hugging Face -> Local furniture fallback
```

Every manifest identifies the geometry provenance. Provider credentials are never included in returned metadata.

> **Fallback geometry is for development and testing.** It is valid and clearly identified as fallback; do not present it as a real-SKU reconstruction.

## 🚀 Quick Start

### 1. Prerequisites

Choose one setup:

- Docker Engine + Docker Compose v2 — recommended
- Python 3.9 + Node.js 20.9+ for local development
- Blender 4.2+ for production zoning/USDZ work
- Optional provider credentials for Tripo3D, Meshy, or Hugging Face

### 2. Start with Docker

> [!TIP]
> Docker is the fastest demo path and includes the complete frontend, backend, and gateway. Provider credentials are optional.

```bash
cp .env.example .env
docker compose up --build
```

Open:

- Frontend: <http://localhost:3000>
- Backend: <http://localhost:8000>
- Interactive API: <http://localhost:8000/docs>
- Gateway: <http://localhost>

The Docker setup uses the local fallback pipeline and does not require provider credentials for a demo.

### 3. Try the pipeline

1. Open <http://localhost:3000>.
2. Upload a front product image or a set of product views.
3. Enter the real furniture dimensions in centimetres.
4. Start reconstruction and poll the job until it completes.
5. Inspect, customize, and publish the 3D asset.
6. Open the generated QR/AR route on a compatible mobile device.

For a one-product local test, follow [LOCAL_DRY_RUN.md](docs/LOCAL_DRY_RUN.md).

## Run locally

Backend:

```bash
python3.9 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
cp .env.example .env
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Frontend in a second terminal:

```bash
cd frontend
npm ci
npm run dev
```

## Configuration

Provider credentials and infrastructure settings are loaded from environment variables or `.env`.

### Geometry providers

```dotenv
TRIPO3D_API_KEY=
TRIPO3D_MODEL_VERSION=P1-20260311
TRIPO3D_FACE_LIMIT=20000
TRIPO3D_TEXTURE_QUALITY=extreme

MESHY_API_KEY=
MESHY_MODEL=latest

HUGGINGFACE_API_TOKEN=
HUGGINGFACE_SPACE_ID=stabilityai/TripoSR

FALLBACK_TO_MOCK=true
```

### Physical scale

```dotenv
REQUIRE_OPERATOR_DIMENSIONS=false
QA_SCALE_TOLERANCE_RATIO=0.05
```

When dimensions are supplied, use:

```json
{
  "length": 220,
  "width": 128,
  "height": 94,
  "unit": "cm"
}
```

- `length` maps to X/width
- `height` maps to Y/height
- `width` maps to Z/depth

Set `REQUIRE_OPERATOR_DIMENSIONS=true` when a successful production manifest must always contain audited physical measurements.

### Storage

Local development:

```dotenv
STORAGE_BACKEND=local
LOCAL_STORAGE_DIR=app/storage
LOCAL_STORAGE_BASE_URL=http://localhost:8000/static
```

S3-compatible storage:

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

Never expose provider, S3, or worker credentials through `NEXT_PUBLIC_*` variables.

### WebAR delivery

```dotenv
CORS_ALLOWED_ORIGINS=https://ar.example.com
AR_BAKE_ALLOWED_ASSET_ORIGINS=https://ar.example.com,https://assets.example.com
NEXT_PUBLIC_MOBILE_VIEWER_ORIGIN=https://ar.example.com
NEXT_PUBLIC_ASSET_URL=https://assets.example.com
NEXT_PUBLIC_API_URL=https://api.example.com
```

Native AR and camera features require trusted HTTPS in realistic mobile deployments.

## 🔌 API

Interactive OpenAPI documentation is available at `/docs`.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Health check |
| `POST` | `/api/v1/pipeline/process` | Submit image, views, or video |
| `POST` | `/api/v1/pipeline/process?sync=true` | Return a pipeline result inline |
| `GET` | `/api/v1/pipeline/jobs/{job_id}` | Poll job status |
| `GET` | `/api/v1/pipeline/manifests/{model_id}` | Retrieve a manifest |
| `GET` | `/api/v1/products` | List stored QA-approved models |
| `POST` | `/api/v1/ar/bake-configured-asset` | Bake selected material zones |
| `POST` | `/api/v1/ar/export-usdz` | Convert GLB to USDZ |
| `POST` | `/api/v1/geometry/generate` | Generate provider-backed GLB geometry |
| `POST` | `/api/v1/geometry/process-zones` | Process mesh zones with Blender |
| `POST` | `/api/v1/textures/compress` | Compress or validate PBR maps |

Submission without `sync=true` returns `202 Accepted` and a `job_id`. Poll the job route until it reaches a terminal state.

AR routes:

- `/ar/{model_id}` — progressive Android/iOS/360 viewer
- `/ar/{model_id}/marker` — model-specific marker mode
- `/ar/marker` — printable 18 cm Hiro marker

## Repository layout

```text
app/
  main.py                 FastAPI routes and lifecycle
  schemas/                API contracts
  services/               Reconstruction, scaling, Blender, QA, storage

frontend/
  app/                    Next.js routes and API proxies
  components/             Viewer, AR launchers, material UI
  lib/                    API client and manifest parsing
  store/                  Zustand configurator state
  tests/                  Frontend Vitest coverage

scripts/                  Benchmarking and local dry-run utilities
benchmark/                Example furniture acceptance CSV
docs/                     Deployment and compatibility runbooks
tests/                    Backend pytest suite
viewer_poc/               Standalone WebAR proof-of-concept
```

## Development

Backend:

```bash
python -m pytest -q
python -m compileall -q app scripts calibrate_a4.py pbr_pipeline.py
ruff check app scripts tests calibrate_a4.py pbr_pipeline.py
```

Frontend:

```bash
cd frontend
npm ci
npm run typecheck
npm run test
npm run build
```

GitHub Actions verifies Python syntax, Ruff lint, backend tests, strict TypeScript, frontend tests, and a production Next.js build.

## 🚢 Production deployment

```bash
cp .env.production.example .env.production
chmod 600 .env.production
docker compose --env-file .env.production \
  -f docker-compose.prod.yml up -d --build
```

The production topology includes FastAPI, Next.js, a private Blender worker, Nginx/TLS routing, S3-compatible storage, read-only containers, resource limits, and health checks.

Before public launch, test:

- GLB and USDZ delivery with the correct MIME types
- Asset CORS and HTTPS delivery
- Camera permissions on the target origin
- One ARCore-compatible Android device
- One iPhone or iPad
- An 18 cm printed Hiro marker at 100% print scale
- Real physical dimensions for representative furniture
- 10–20 benchmark products

Runbooks:

- [Liara VPS deployment](docs/LIARA_OAT_DEPLOYMENT.md)
- [WebAR compatibility and fallbacks](docs/WEBAR_COMPATIBILITY_FALLBACK.md)
- [Local dry run](docs/LOCAL_DRY_RUN.md)
- [Persian photography protocol](docs/OAT_PHOTOGRAPHY_PROTOCOL_FA.md)

## Benchmarks and OAT

```bash
cp benchmark/skus.example.csv benchmark/skus.csv
python3 scripts/benchmark_skus.py \
  --csv benchmark/skus.csv \
  --api-url https://api.example.com
```

Useful acceptance gates:

- End-to-end success and QA pass rates
- Provider success without fallback
- Payload size and asset reachability
- MIME/CORS correctness
- Measured physical scale
- Mobile placement accuracy

The benchmark runner is sequential so it respects the reference topology's single Blender worker.

## Current status and limitations

This is a strong MVP and research platform, not a measurement-certified production system.

- AI-generated geometry may require human geometry review.
- Provider PBR quality depends on reconstruction inputs and provider results.
- Real 1:1 placement needs operator/CAD dimensions or reliable measured references.
- Marker AR has no environment meshing or real-world occlusion.
- Marker accuracy depends on print scale, lighting, camera calibration, and visibility.
- The in-memory job registry is process-local; durable scale-out needs Redis, PostgreSQL, or a durable queue.
- Authentication, multi-tenancy, billing, moderation, analytics, and lifecycle management are not complete catalog products.
- No provider or S3 credentials are bundled with the repository.

## Documentation

- [Local dry run](docs/LOCAL_DRY_RUN.md)
- [Liara OAT deployment](docs/LIARA_OAT_DEPLOYMENT.md)
- [WebAR compatibility and fallbacks](docs/WEBAR_COMPATIBILITY_FALLBACK.md)
- [Persian photography protocol](docs/OAT_PHOTOGRAPHY_PROTOCOL_FA.md)
- [Implementation and scale report](report.md)

## 🤝 Contributing

Contributions are welcome. Good starting areas:

- Improved reconstruction and topology
- Provider adapter resilience
- Durable distributed jobs
- Authentication and multi-user catalogs
- Automated visual and physical-scale benchmarks
- Additional PBR presets
- iOS and Android device-matrix automation
- Accessibility and translations

Before submitting a pull request:

1. Keep API and manifest changes backward-compatible.
2. Update Pydantic and TypeScript contracts together.
3. Add focused backend or frontend tests.
4. Run the relevant CI commands locally.
5. Never commit API keys or storage credentials.

## 🔐 Security

Do not publish `.env`, `.env.production`, access keys, provider tokens, or worker secrets. Keep provider, asset-storage, and worker credentials server-side.

Report suspected vulnerabilities privately to the repository owner rather than opening a public issue.

---

<div align="center">

**If this project is useful, star the repository and share the feature or benchmark you would like to improve.**

</div>
