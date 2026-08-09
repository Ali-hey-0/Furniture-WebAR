# Liara OAT Deployment Runbook

This stack targets one Ubuntu 22.04 Liara VPS with 4 vCPU / 8 GB RAM and
Liara S3-compatible Object Storage. It deliberately runs one API process and
one Blender process at a time.

## Production topology

- `nginx`: public ports 80/443, TLS termination, API/AR routing, asset CORS.
- `frontend`: private Next.js service on port 3000.
- `backend`: private FastAPI service on port 8000.
- `blender-worker`: private authenticated service on port 8010.
- Liara Object Storage: canonical GLB, USDZ, KTX2, and manifest storage.

The backend sends zoning work to the private Blender service. Both sides
enforce `MAX_BLENDER_WORKERS=1`; the worker also runs one Uvicorn process.
This constraint must not be raised on the 8 GB OAT server.

## 1. DNS and storage prerequisites

Create these public DNS A records before running the bootstrap:

| Record | Target |
| --- | --- |
| `api.yourdomain.ir` | Liara VPS public IPv4 |
| `ar.yourdomain.ir` | Liara VPS public IPv4 |
| `assets.yourdomain.ir` | Liara VPS public IPv4 |

Create a Liara Object Storage bucket and collect its exact S3 endpoint,
access key, secret key, bucket name, and region from the Liara console.

The OAT asset proxy performs unsigned browser `GET`/`HEAD` requests to the
bucket. Therefore the published asset keys must be publicly readable. Keep
list/write operations private. For a private catalog, replace public reads
with presigned URLs before production.

The A record for `assets` intentionally routes OAT downloads through Nginx so
MIME and CORS behaviour is deterministic. Before a public launch, attach the
asset domain directly to Liara Object Storage/CDN if available; otherwise the
VPS remains in the asset download path.

## 2. Configure secrets

```bash
cd /opt/arcore
cp .env.production.example .env.production
chmod 600 .env.production
nano .env.production
```

Replace every `CHANGE_ME` value. In particular:

- `PUBLIC_IPV4`
- `CERTBOT_EMAIL`
- `TRIPO3D_API_KEY`
- `S3_ENDPOINT_URL`
- `S3_ACCESS_KEY_ID`
- `S3_SECRET_ACCESS_KEY`
- all three public domains

Set `S3_ENDPOINT_URL` to the S3-compatible data-plane endpoint shown by
Liara, not Liara's account-management OpenAPI URL. The setup script derives
`S3_ENDPOINT_HOST` from this URL. The OAT profile pins
`S3_ADDRESSING_STYLE=virtual` and publishes assets at Liara's virtual-host
URL, for example `https://arcore-assets-test.storage.c2.liara.site`. This is
important for WebAR: Scene Viewer and Quick Look may fetch a model without an
`Origin` header, while the path-style URL can return 404 for that request.
The template shows
`https://storage.iran.liara.space` as an example; use the exact endpoint
provided by the Liara Object Storage console. Liara's
`storage-service.iran.liara.ir` address is its management API, not the S3
data endpoint.

If direct Tripo egress is blocked at the HTTP layer, set
`TRIPO_PROXY_URL=https://user:password@proxy.example:443`. The proxy is
passed to the shared HTTPX client for Tripo requests without code changes.

`.env.production` is ignored by Git. Do not commit it or paste it into logs.

## 3. Single-command bootstrap

```bash
sudo bash setup_server.sh
```

The bootstrap performs these guarded operations:

1. validates Ubuntu 22.04 and required production settings;
2. installs a `systemd-resolved` drop-in for the requested DNS pair;
3. applies that pair to Docker daemon DNS;
4. installs Docker Engine, Compose, Certbot, and host utilities;
5. checks A records before requesting certificates;
6. obtains one Let's Encrypt certificate for `api`, `ar`, and `assets`;
7. builds and starts the four-service Compose stack;
8. verifies API health plus GLB MIME and wildcard asset CORS.

The DNS change is persistent and system-wide. It routes DNS queries through
the configured third-party resolvers; review this with the security owner.
It can be reverted with:

```bash
sudo bash setup_server.sh --restore-dns
```

DNS substitution can solve DNS-level filtering, but it cannot guarantee that
Tripo accepts traffic from an Iran IP. A provider-side geographic 403 needs a
contractually permitted outbound proxy or an application host in a supported
region. The backend logs the HTTP status and sanitized provider message and
then follows the configured fallback policy.

## 4. Operations

```bash
# Service state
docker compose --env-file .env.production -f docker-compose.prod.yml ps

# Recent logs without printing environment secrets
docker compose --env-file .env.production -f docker-compose.prod.yml \
  logs --tail=200 backend blender-worker nginx

# Rebuild after a source update
docker compose --env-file .env.production -f docker-compose.prod.yml \
  up -d --build --remove-orphans

# Validate certificate renewal
certbot renew --dry-run
```

The certificate deploy hook reloads Nginx automatically after renewal.

## 5. WebAR acceptance checks

```bash
curl -fsS https://api.yourdomain.ir/health
curl -sSI https://assets.yourdomain.ir/path/to/model.glb
curl -sSI https://assets.yourdomain.ir/path/to/model.usdz
```

Expected critical headers:

```text
Content-Type: model/gltf-binary
Content-Type: model/vnd.usdz+zip
Access-Control-Allow-Origin: *
Cross-Origin-Resource-Policy: cross-origin
```

Validate the final AR links on at least one ARCore-capable Android device and
one ARKit-capable iPhone. HTTPS is necessary, but device AR capability is
still required; no web implementation can make Scene Viewer or Quick Look
work on every phone model.

## 6. Benchmark 10-20 real SKUs

Copy the sample CSV and place real source images beside it:

```bash
cp benchmark/skus.example.csv benchmark/skus.csv
nano benchmark/skus.csv
python3 scripts/benchmark_skus.py \
  --csv benchmark/skus.csv \
  --api-url https://api.yourdomain.ir
```

The runner is intentionally sequential to respect Blender concurrency 1. It
submits asynchronous jobs, polls them, verifies HTTPS assets/MIME/CORS, and
writes JSON and CSV evidence under `reports/`.

Default OAT gates:

- 10-20 distinct SKUs;
- at least 90% end-to-end success and QA pass rate;
- at least 80% generated by primary Tripo without fallback;
- payload at or below 5 MB per successful manifest;
- unique output model IDs;
- valid asset responses, MIME types, and wildcard CORS.

Do not approve OAT from fallback-sofa results alone. Review geometry fidelity,
texture fidelity, physical-scale variance, floor placement, Android
Scene Viewer, and Apple Quick Look for every successful SKU.
