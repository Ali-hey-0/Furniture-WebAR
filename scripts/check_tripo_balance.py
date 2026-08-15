"""Check the server-side Tripo API wallet without exposing the API key.

Compatible with Python 3.9.  The key is read from the process environment or
an ignored dotenv file and is never printed or included in an exception.
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Dict, Optional, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


DEFAULT_BASE_URL = "https://api.tripo3d.ai/v2/openapi"


def _read_dotenv(path: Path) -> Dict[str, str]:
    values = {}  # type: Dict[str, str]
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _setting(name: str, dotenv_values: Dict[str, str]) -> Optional[str]:
    value = os.environ.get(name, dotenv_values.get(name, "")).strip()
    return value or None


def fetch_balance(api_key: str, base_url: str, timeout: float = 30.0) -> Dict[str, float]:
    """Return available and frozen credits from Tripo's official endpoint."""

    normalized_base = base_url.strip().rstrip("/")
    parsed = urlsplit(normalized_base)
    if parsed.scheme != "https" or parsed.hostname != "api.tripo3d.ai":
        raise ValueError("TRIPO3D_BASE_URL must use https://api.tripo3d.ai")
    request = Request(
        "{0}/user/balance".format(normalized_base),
        headers={
            "Accept": "application/json",
            "Authorization": "Bearer {0}".format(api_key),
            "User-Agent": "ARCore-Tripo-Balance/1.0",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise RuntimeError(
            "Tripo balance endpoint returned HTTP {0}".format(exc.code)
        ) from exc
    except URLError as exc:
        raise RuntimeError("Tripo balance endpoint is unreachable") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Tripo balance response is not valid JSON") from exc
    if not isinstance(payload, dict) or payload.get("code") != 0:
        raise RuntimeError("Tripo balance endpoint returned an API error")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("Tripo balance response is missing data")
    try:
        balance = float(data["balance"])
        frozen = float(data["frozen"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Tripo balance response is missing credit values") from exc
    return {"balance": balance, "frozen": frozen}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env.production")
    parser.add_argument("--timeout", type=float, default=30.0)
    arguments = parser.parse_args(argv)
    dotenv_values = _read_dotenv(Path(arguments.env_file))
    api_key = _setting("TRIPO3D_API_KEY", dotenv_values)
    if api_key is None:
        print("TRIPO3D_API_KEY is missing", file=sys.stderr)
        return 2
    base_url = _setting("TRIPO3D_BASE_URL", dotenv_values) or DEFAULT_BASE_URL
    try:
        balance = fetch_balance(api_key, base_url, timeout=arguments.timeout)
    except (ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(balance, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
