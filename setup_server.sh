#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${SCRIPT_DIR}/.env.production"
COMPOSE_FILE="${SCRIPT_DIR}/docker-compose.prod.yml"
DNS_DROP_IN="/etc/systemd/resolved.conf.d/99-arcore-anti-sanction-dns.conf"
DOCKER_DAEMON_CONFIG="/etc/docker/daemon.json"
CERTS_DIR="${SCRIPT_DIR}/certs"

log() {
  printf '[ARCore OAT] %s\n' "$*"
}

fail() {
  printf '[ARCore OAT] ERROR: %s\n' "$*" >&2
  exit 1
}

env_value() {
  local key="$1"
  sed -n "s/^${key}=//p" "${ENV_FILE}" | tail -n 1 | tr -d '\r'
}

require_secret_value() {
  local key="$1"
  local value
  value="$(env_value "${key}")"
  if [[ -z "${value}" || "${value}" == *CHANGE_ME* ]]; then
    fail "${key} must be configured in .env.production"
  fi
}

replace_env_value() {
  local key="$1"
  local value="$2"
  python3 - "${ENV_FILE}" "${key}" "${value}" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
key = sys.argv[2]
value = sys.argv[3]
lines = path.read_text(encoding="utf-8").splitlines()
replacement = "{0}={1}".format(key, value)
for index, line in enumerate(lines):
    if line.startswith("{0}=".format(key)):
        lines[index] = replacement
        break
else:
    lines.append(replacement)
path.write_text("\n".join(lines) + "\n", encoding="utf-8")
PY
}

restore_dns() {
  log "Removing the ARCore systemd-resolved DNS drop-in"
  rm -f "${DNS_DROP_IN}"
  if [[ -f "${DOCKER_DAEMON_CONFIG}.arcore-backup" ]]; then
    cp "${DOCKER_DAEMON_CONFIG}.arcore-backup" "${DOCKER_DAEMON_CONFIG}"
  elif [[ -f "${DOCKER_DAEMON_CONFIG}" ]]; then
    python3 - "${DOCKER_DAEMON_CONFIG}" <<'PY'
from pathlib import Path
import json
import sys

path = Path(sys.argv[1])
payload = json.loads(path.read_text(encoding="utf-8"))
payload.pop("dns", None)
path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
PY
  fi
  systemctl restart systemd-resolved
  if systemctl is-active --quiet docker; then
    systemctl restart docker
  fi
  log "DNS configuration restored"
}

if [[ "${EUID}" -ne 0 ]]; then
  fail "run this script as root: sudo bash setup_server.sh"
fi

if [[ "${1:-}" == "--restore-dns" ]]; then
  restore_dns
  exit 0
fi

[[ -f /etc/os-release ]] || fail "unable to identify the operating system"
# shellcheck disable=SC1091
source /etc/os-release
[[ "${ID:-}" == "ubuntu" ]] || fail "this bootstrap supports Ubuntu only"
[[ "${VERSION_ID:-}" == "22.04" ]] || fail "Ubuntu 22.04 is required"

if [[ ! -f "${ENV_FILE}" ]]; then
  cp "${SCRIPT_DIR}/.env.production.example" "${ENV_FILE}"
  chmod 600 "${ENV_FILE}"
  fail ".env.production was created from the template; fill it and rerun"
fi
chmod 600 "${ENV_FILE}"

for key in \
  API_DOMAIN \
  AR_DOMAIN \
  ASSETS_DOMAIN \
  TRIPO3D_API_KEY \
  S3_ENDPOINT_URL \
  S3_ACCESS_KEY_ID \
  S3_SECRET_ACCESS_KEY \
  S3_BUCKET_NAME; do
  require_secret_value "${key}"
done

if [[ "$(env_value MAX_BLENDER_WORKERS)" != "1" ]]; then
  fail "MAX_BLENDER_WORKERS must be exactly 1 on the 4 vCPU / 8 GB OAT host"
fi

if [[ "$(env_value BLENDER_WORKER_TOKEN)" == *CHANGE_ME* || -z "$(env_value BLENDER_WORKER_TOKEN)" ]]; then
  replace_env_value "BLENDER_WORKER_TOKEN" "$(
    python3 -c 'import secrets; print(secrets.token_hex(32))'
  )"
  log "Generated a private Blender worker token"
fi

S3_ENDPOINT_URL_VALUE="$(env_value S3_ENDPOINT_URL)"
S3_ENDPOINT_HOST_DERIVED="$(
  python3 - "${S3_ENDPOINT_URL_VALUE}" <<'PY'
from urllib.parse import urlsplit
import sys

parsed = urlsplit(sys.argv[1])
if parsed.scheme != "https" or not parsed.hostname:
    raise SystemExit("S3_ENDPOINT_URL must be an HTTPS URL")
print(parsed.hostname)
PY
)"
if [[ "$(env_value S3_ENDPOINT_HOST)" != "${S3_ENDPOINT_HOST_DERIVED}" ]]; then
  replace_env_value "S3_ENDPOINT_HOST" "${S3_ENDPOINT_HOST_DERIVED}"
  log "Derived S3_ENDPOINT_HOST from S3_ENDPOINT_URL"
fi

DNS_PRIMARY="$(env_value ANTI_SANCTION_DNS_PRIMARY)"
DNS_SECONDARY="$(env_value ANTI_SANCTION_DNS_SECONDARY)"
DNS_PRIMARY="${DNS_PRIMARY:-10.202.10.202}"
DNS_SECONDARY="${DNS_SECONDARY:-10.202.10.102}"
CUSTOM_DNS_ACTIVE=true
[[ -n "${DNS_PRIMARY}" && -n "${DNS_SECONDARY}" ]] || \
  fail "both anti-sanction DNS addresses must be configured"

RESOLV_CONF_TARGET="$(readlink -f /etc/resolv.conf 2>/dev/null || true)"

# Liara and some other VPS providers manage /etc/resolv.conf as a protected
# file or bind mount. Replacing it is unnecessary when the provider resolver
# already works and can fail even as root with "Operation not permitted".
# Only configure the systemd-resolved drop-in when /etc/resolv.conf already
# points at a systemd-resolved runtime file; never force ownership of it.
if [[ "${RESOLV_CONF_TARGET}" == /run/systemd/resolve/* ]]; then
  log "Configuring persistent systemd-resolved anti-sanction DNS"
  install -d -m 0755 /etc/systemd/resolved.conf.d
  install -m 0644 /dev/null "${DNS_DROP_IN}"
  printf '%s\n' \
    '[Resolve]' \
    "DNS=${DNS_PRIMARY} ${DNS_SECONDARY}" \
    'Domains=~.' \
    'DNSSEC=no' \
    'DNSOverTLS=no' > "${DNS_DROP_IN}"
  systemctl enable --now systemd-resolved
  systemctl restart systemd-resolved
  resolvectl flush-caches

  # Some VPS networks do not route the configured anti-sanction resolvers. Do
  # not let that make apt fail with an opaque "Temporary failure resolving";
  # preserve the provider resolver as a controlled fallback when it works.
  if ! getent ahostsv4 archive.ubuntu.com >/dev/null 2>&1; then
    log "Configured DNS resolvers cannot resolve archive.ubuntu.com; restoring provider DNS"
    rm -f "${DNS_DROP_IN}"
    systemctl restart systemd-resolved
    resolvectl flush-caches
    getent ahostsv4 archive.ubuntu.com >/dev/null 2>&1 || \
      fail "no working DNS resolver; check Liara network/DNS settings before retrying"
    CUSTOM_DNS_ACTIVE=false
  fi
else
  log "Keeping provider-managed /etc/resolv.conf unchanged (${RESOLV_CONF_TARGET:-unknown target})"
  rm -f "${DNS_DROP_IN}"
  CUSTOM_DNS_ACTIVE=false
  getent ahostsv4 archive.ubuntu.com >/dev/null 2>&1 || \
    fail "provider DNS cannot resolve archive.ubuntu.com; check Liara network/DNS settings"
fi

log "Updating Ubuntu packages and installing host prerequisites"
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install --no-install-recommends -y \
  ca-certificates \
  certbot \
  curl \
  dnsutils \
  gnupg \
  openssl \
  python3 \
  ufw

if ! command -v docker >/dev/null 2>&1 || \
  ! docker compose version >/dev/null 2>&1; then
  log "Installing Docker Engine/Compose from Docker's apt repository"
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
    -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: ${UBUNTU_CODENAME:-jammy}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
  apt-get update
  if ! command -v docker >/dev/null 2>&1; then
    apt-get install --no-install-recommends -y \
      docker-ce \
      docker-ce-cli \
      containerd.io \
      docker-buildx-plugin \
      docker-compose-plugin
  else
    apt-get install --no-install-recommends -y \
      docker-buildx-plugin \
      docker-compose-plugin
  fi
fi

log "Configuring Docker daemon DNS"
install -d -m 0755 /etc/docker
if [[ -f "${DOCKER_DAEMON_CONFIG}" && ! -f "${DOCKER_DAEMON_CONFIG}.arcore-backup" ]]; then
  cp "${DOCKER_DAEMON_CONFIG}" "${DOCKER_DAEMON_CONFIG}.arcore-backup"
fi
python3 - "${DOCKER_DAEMON_CONFIG}" "${DNS_PRIMARY}" "${DNS_SECONDARY}" "${CUSTOM_DNS_ACTIVE}" <<'PY'
from pathlib import Path
import json
import sys

path = Path(sys.argv[1])
if path.exists() and path.read_text(encoding="utf-8").strip():
    payload = json.loads(path.read_text(encoding="utf-8"))
else:
    payload = {}
if sys.argv[4].lower() == "true":
    payload["dns"] = [sys.argv[2], sys.argv[3]]
else:
    payload.pop("dns", None)
temporary_path = path.with_suffix(".tmp")
temporary_path.write_text(
    json.dumps(payload, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
temporary_path.replace(path)
PY
systemctl enable --now docker
systemctl restart docker

if [[ "${CUSTOM_DNS_ACTIVE}" == "true" ]]; then
  log "Docker is using the configured anti-sanction DNS pair"
else
  log "Docker is using the Liara/provider resolver fallback"
fi

log "Validating external DNS and provider reachability"
resolvectl query registry-1.docker.io >/dev/null
resolvectl query api.tripo3d.ai >/dev/null
curl --connect-timeout 15 --max-time 30 --silent --show-error \
  --output /dev/null https://api.tripo3d.ai/v2/openapi/
curl --connect-timeout 15 --max-time 30 --silent --show-error \
  --output /dev/null "${S3_ENDPOINT_URL_VALUE}/"

PUBLIC_IPV4="$(env_value PUBLIC_IPV4)"
if [[ -z "${PUBLIC_IPV4}" ]]; then
  PUBLIC_IPV4="$(dig +short A "$(env_value API_DOMAIN)" | grep -E '^[0-9.]+$' | head -n 1 || true)"
fi
DNS_PROPAGATION_TIMEOUT_SECONDS="$(env_value DNS_PROPAGATION_TIMEOUT_SECONDS)"
DNS_POLL_INTERVAL_SECONDS="$(env_value DNS_POLL_INTERVAL_SECONDS)"
CHECK_ASSETS_A_RECORD="$(env_value CHECK_ASSETS_A_RECORD)"
DNS_PROPAGATION_TIMEOUT_SECONDS="${DNS_PROPAGATION_TIMEOUT_SECONDS:-900}"
DNS_POLL_INTERVAL_SECONDS="${DNS_POLL_INTERVAL_SECONDS:-10}"
CHECK_ASSETS_A_RECORD="${CHECK_ASSETS_A_RECORD:-false}"
[[ "${DNS_PROPAGATION_TIMEOUT_SECONDS}" =~ ^[0-9]+$ ]] || \
  fail "DNS_PROPAGATION_TIMEOUT_SECONDS must be an integer"
[[ "${DNS_POLL_INTERVAL_SECONDS}" =~ ^[0-9]+$ ]] || \
  fail "DNS_POLL_INTERVAL_SECONDS must be an integer"

wait_for_dns_records() {
  if [[ -z "${PUBLIC_IPV4}" ]]; then
    log "PUBLIC_IPV4 is not set; skipping strict A-record-to-VPS assertion"
    return 0
  fi
  local deadline=$((SECONDS + DNS_PROPAGATION_TIMEOUT_SECONDS))
  local unresolved
  local domain_key
  local domain
  while true; do
    unresolved=""
    domain_keys=(API_DOMAIN AR_DOMAIN)
    if [[ "${CHECK_ASSETS_A_RECORD,,}" == "true" ]]; then
      domain_keys+=(ASSETS_DOMAIN)
    fi
    for domain_key in "${domain_keys[@]}"; do
      domain="$(env_value "${domain_key}")"
      if ! dig +short A "${domain}" | grep -Fxq "${PUBLIC_IPV4}"; then
        unresolved="${unresolved} ${domain}"
      fi
    done
    if [[ -z "${unresolved// /}" ]]; then
      log "All WebAR A records resolve to ${PUBLIC_IPV4}"
      return 0
    fi
    if (( SECONDS >= deadline )); then
      fail "DNS propagation timed out; unresolved:${unresolved}"
    fi
    log "Waiting for DNS propagation; unresolved:${unresolved}; retrying in ${DNS_POLL_INTERVAL_SECONDS}s"
    sleep "${DNS_POLL_INTERVAL_SECONDS}"
  done
}

wait_for_dns_records

log "Configuring the host firewall"
if ufw app info OpenSSH >/dev/null 2>&1; then
  ufw allow OpenSSH
else
  # Minimal Ubuntu/container images may not ship the OpenSSH UFW profile.
  ufw allow 22/tcp comment 'ARCore SSH'
fi

# Nginx runs inside Docker, so the host does not necessarily have the
# /etc/ufw/applications.d/nginx profile that provides the "Nginx Full" alias.
# Open only the ports published by the production Nginx container.
ufw allow 80/tcp comment 'ARCore HTTP'
ufw allow 443/tcp comment 'ARCore HTTPS'
ufw --force enable

CERT_NAME="$(env_value CERTBOT_CERT_NAME)"
API_DOMAIN="$(env_value API_DOMAIN)"
AR_DOMAIN="$(env_value AR_DOMAIN)"
ASSETS_DOMAIN="$(env_value ASSETS_DOMAIN)"
CERTBOT_EMAIL="$(env_value CERTBOT_EMAIL)"

validate_tls_assets() {
  local cert_path="$1"
  local key_path="$2"
  [[ -s "${cert_path}" && -s "${key_path}" ]] || \
    fail "TLS assets are missing: ${cert_path} and ${key_path}"
  openssl x509 -in "${cert_path}" -noout >/dev/null || \
    fail "invalid TLS certificate: ${cert_path}"
  openssl pkey -in "${key_path}" -check -noout >/dev/null 2>&1 || \
    fail "invalid TLS private key: ${key_path}"

  local cert_fingerprint
  local key_fingerprint
  cert_fingerprint="$(openssl x509 -in "${cert_path}" -pubkey -noout | \
    openssl pkey -pubin -outform DER 2>/dev/null | sha256sum | awk '{print $1}')"
  key_fingerprint="$(openssl pkey -in "${key_path}" -pubout 2>/dev/null | \
    openssl pkey -pubin -outform DER 2>/dev/null | sha256sum | awk '{print $1}')"
  [[ -n "${cert_fingerprint}" && "${cert_fingerprint}" == "${key_fingerprint}" ]] || \
    fail "TLS certificate and private key do not match"

  local san_list
  san_list="$(openssl x509 -in "${cert_path}" -noout -ext subjectAltName 2>/dev/null || true)"
  for domain in "${API_DOMAIN}" "${AR_DOMAIN}"; do
    grep -Fq "DNS:${domain}" <<<"${san_list}" || \
      fail "TLS certificate SAN does not include ${domain}"
  done
  log "TLS certificate/key pair validated for ${API_DOMAIN} and ${AR_DOMAIN}"
}

install -d -m 0755 "${CERTS_DIR}"
if [[ -s "${CERTS_DIR}/fullchain.pem" && -s "${CERTS_DIR}/privateKey.pem" ]]; then
  log "Using the supplied TLS files from ${CERTS_DIR}"
  validate_tls_assets "${CERTS_DIR}/fullchain.pem" "${CERTS_DIR}/privateKey.pem"
elif [[ -n "${CERT_NAME}" && -f "/etc/letsencrypt/live/${CERT_NAME}/fullchain.pem" ]]; then
  log "Using the existing Certbot certificate ${CERT_NAME}"
  cp "/etc/letsencrypt/live/${CERT_NAME}/fullchain.pem" "${CERTS_DIR}/fullchain.pem"
  cp "/etc/letsencrypt/live/${CERT_NAME}/privkey.pem" "${CERTS_DIR}/privateKey.pem"
  chmod 0644 "${CERTS_DIR}/fullchain.pem"
  chmod 0600 "${CERTS_DIR}/privateKey.pem"
  validate_tls_assets "${CERTS_DIR}/fullchain.pem" "${CERTS_DIR}/privateKey.pem"
else
  [[ -n "${CERT_NAME}" && -n "${CERTBOT_EMAIL}" ]] || \
    fail "Provide certs/fullchain.pem + certs/privateKey.pem, or set CERTBOT_CERT_NAME and CERTBOT_EMAIL"
  log "Issuing a Let's Encrypt certificate for the API and AR origins"
  docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" stop nginx \
    >/dev/null 2>&1 || true
  certificate_issued=0
  for cert_attempt in 1 2 3 4; do
    certbot_domains=(
      -d "${API_DOMAIN}"
      -d "${AR_DOMAIN}"
    )
    if [[ "${CHECK_ASSETS_A_RECORD,,}" == "true" ]]; then
      certbot_domains+=( -d "${ASSETS_DOMAIN}" )
    fi
    if certbot certonly \
      --standalone \
      --http-01-port 80 \
      --preferred-challenges http-01 \
      --non-interactive \
      --agree-tos \
      --no-eff-email \
      --keep-until-expiring \
      --expand \
      --cert-name "${CERT_NAME}" \
      --email "${CERTBOT_EMAIL}" \
      "${certbot_domains[@]}"; then
      certificate_issued=1
      break
    fi
    if [[ "${cert_attempt}" -lt 4 ]]; then
      retry_delay=$((cert_attempt * 30))
      log "Certbot attempt ${cert_attempt} failed; rechecking DNS and retrying in ${retry_delay}s"
      wait_for_dns_records
      sleep "${retry_delay}"
    fi
  done
  [[ "${certificate_issued}" -eq 1 ]] || \
    fail "Let's Encrypt issuance failed after four attempts"
  cp "/etc/letsencrypt/live/${CERT_NAME}/fullchain.pem" "${CERTS_DIR}/fullchain.pem"
  cp "/etc/letsencrypt/live/${CERT_NAME}/privkey.pem" "${CERTS_DIR}/privateKey.pem"
  chmod 0644 "${CERTS_DIR}/fullchain.pem"
  chmod 0600 "${CERTS_DIR}/privateKey.pem"
  validate_tls_assets "${CERTS_DIR}/fullchain.pem" "${CERTS_DIR}/privateKey.pem"
fi

if [[ -n "${CERT_NAME}" && -d "/etc/letsencrypt/live/${CERT_NAME}" ]]; then
  install -d -m 0755 /etc/letsencrypt/renewal-hooks/deploy
  cat > /etc/letsencrypt/renewal-hooks/deploy/arcore-nginx-reload.sh <<EOF
#!/usr/bin/env sh
set -eu
install -m 0644 '/etc/letsencrypt/live/${CERT_NAME}/fullchain.pem' '${CERTS_DIR}/fullchain.pem'
install -m 0600 '/etc/letsencrypt/live/${CERT_NAME}/privkey.pem' '${CERTS_DIR}/privateKey.pem'
cd '${SCRIPT_DIR}'
docker compose --env-file '${ENV_FILE}' -f '${COMPOSE_FILE}' exec -T nginx nginx -s reload
EOF
  chmod 0755 /etc/letsencrypt/renewal-hooks/deploy/arcore-nginx-reload.sh
  systemctl enable --now certbot.timer
else
  log "Supplied TLS files are in use; configure renewal with the certificate issuer"
fi

log "Validating and building the production Compose stack"
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" config --quiet
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" pull nginx
# `nginx -t` resolves upstream hostnames while parsing the configuration.
# During this pre-build validation the backend/frontend containers do not
# exist yet, so run the already-pulled image without a network and provide
# loopback-only host entries. Nginx does not connect to upstreams during a
# syntax test; the production container uses real Compose DNS at run time.
docker run --rm --network none \
  --add-host backend:127.0.0.1 \
  --add-host frontend:127.0.0.1 \
  --volume "${SCRIPT_DIR}/nginx.conf:/etc/nginx/conf.d/default.conf:ro" \
  --volume "${CERTS_DIR}:/etc/nginx/certs:ro" \
  nginx:1.28-alpine nginx -t

log "Validating the frontend package-lock and Next.js binary contract"
python3 - "${SCRIPT_DIR}/frontend/package.json" \
  "${SCRIPT_DIR}/frontend/package-lock.json" <<'PY'
import json
import sys
from pathlib import Path

manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
lockfile = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
manifest_dependencies = manifest.get("dependencies", {})
locked_packages = lockfile.get("packages", {})
locked_root = locked_packages.get("", {})
locked_dependencies = locked_root.get("dependencies", {})
next_range = manifest_dependencies.get("next")
if not next_range:
    raise SystemExit("frontend/package.json must list next in dependencies")
if locked_dependencies.get("next") != next_range:
    raise SystemExit("frontend package.json and package-lock.json are out of sync")
next_package = locked_packages.get("node_modules/next", {})
if next_package.get("bin", {}).get("next") != "dist/bin/next":
    raise SystemExit("package-lock.json is missing the Next.js binary contract")
print("Frontend lock contract ready: next {0}".format(
    next_package.get("version", "unknown")
))
PY

# Build the frontend first so dependency regressions fail before downloading
# and compiling the much larger Blender worker image.
docker compose --progress plain --env-file "${ENV_FILE}" \
  -f "${COMPOSE_FILE}" build --pull frontend
docker compose --progress plain --env-file "${ENV_FILE}" \
  -f "${COMPOSE_FILE}" build --pull backend blender-worker
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" up -d --remove-orphans

# Use a unique key on every bootstrap so an edge cache cannot return headers
# from an earlier deployment. The OAT Liara access key rejects PutBucketCors;
# the managed public endpoint is verified below by sending the same Origin.
# The current Liara key can reject PutBucketCors even when object writes work,
# so this bootstrap deliberately avoids that administrative API call.
# header that the production frontend will use.
OAT_PROBE_KEY="oat/bootstrap-header-probe-$(date -u +%Y%m%dT%H%M%SZ)-$$.glb"
log "Verifying authenticated write access to Liara Object Storage"
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" \
  exec -T -e OAT_PROBE_KEY="${OAT_PROBE_KEY}" backend python - <<'PY'
import asyncio
import os

from app.config import Settings
from app.services.geometry_service import build_minimal_triangle_glb
from app.services.storage_service import StorageService


async def main():
    service = StorageService(settings=Settings())
    try:
        url = await service.upload_bytes(
            build_minimal_triangle_glb(),
            os.environ["OAT_PROBE_KEY"],
            "model/gltf-binary",
        )
        if not url.startswith("https://"):
            raise RuntimeError("storage probe did not return an HTTPS URL")
    finally:
        await service.aclose()


asyncio.run(main())
PY

log "Waiting for the public API health endpoint"
health_ready=0
for _ in $(seq 1 30); do
  if curl --fail --silent --show-error \
    "https://${API_DOMAIN}/health" >/dev/null; then
    health_ready=1
    break
  fi
  sleep 2
done
[[ "${health_ready}" -eq 1 ]] || fail "public API health check did not pass"

log "Checking WebAR MIME and CORS headers"
GLB_HEADERS="$(
  curl --fail --silent --show-error --head \
    --header "Origin: https://${AR_DOMAIN}" \
    "https://${ASSETS_DOMAIN}/${OAT_PROBE_KEY}"
)"
grep -Eiq '^content-type:[[:space:]]*model/gltf-binary' <<<"${GLB_HEADERS}" || \
  fail "GLB MIME header is missing"
CORS_ORIGIN="$(
  awk -F: '
    tolower($1) == "access-control-allow-origin" {
      value = substr($0, index($0, ":") + 1)
      sub(/^[[:space:]]+/, "", value)
      sub(/\r$/, "", value)
      print value
      exit
    }
  ' <<<"${GLB_HEADERS}"
)"
if [[ "${CORS_ORIGIN}" != "*" && "${CORS_ORIGIN}" != "https://${AR_DOMAIN}" ]]; then
  fail "asset CORS origin is missing or invalid (expected * or https://${AR_DOMAIN})"
fi

docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" \
  exec -T -e OAT_PROBE_KEY="${OAT_PROBE_KEY}" backend python - <<'PY'
import asyncio
import os

from app.config import Settings
from app.services.storage_service import StorageService


async def main():
    service = StorageService(settings=Settings())
    try:
        client = service._create_s3_client()
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            None,
            lambda: client.delete_object(
                Bucket=service.settings.R2_BUCKET_NAME,
                Key=os.environ["OAT_PROBE_KEY"],
            ),
        )
    finally:
        await service.aclose()


asyncio.run(main())
PY

log "Deployment completed successfully"
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" ps
printf '\nRun the SKU benchmark with:\n'
printf 'python3 scripts/benchmark_skus.py --csv benchmark/skus.csv --api-url https://%s\n' "${API_DOMAIN}"
