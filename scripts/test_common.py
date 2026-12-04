#!/usr/bin/env python3
"""
Shared HTTP, authentication, multipart upload, production-isolation guards, and
assertion helpers for TYYOJ integration and verification suites.
"""

import json
import os
from pathlib import Path
import random
import string
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

SCRIPT_DIR = str(Path(__file__).resolve().parent)
INFRA_DIR = str(Path(os.environ.get("TYYOJ_INFRA_DIR") or Path(SCRIPT_DIR).parent).resolve())
ROOT_DIR = str(Path(os.environ.get("TYYOJ_ROOT") or Path(INFRA_DIR).parent).resolve())
BASE_URL = os.environ.get("TYYOJ_BASE_URL", "http://127.0.0.1:7729").rstrip("/")
API_BASE = f"{BASE_URL}/api/v2"
BRIDGE_HOST = os.environ.get("TYYOJ_BRIDGE_HOST", "127.0.0.1")
BRIDGE_PORT = int(os.environ.get("TYYOJ_BRIDGE_PORT", "9999"))
MEDIA_URL = os.environ.get("TYYOJ_MEDIA_URL", "http://127.0.0.1:8081").rstrip("/")
REDIS_DB = int(os.environ.get("TYYOJ_REDIS_DB", "0"))

FORBIDDEN_LEAKS = (
    "sqlx",
    "postgres",
    "traceback",
    "stacktrace",
    "panic at",
    "constraint",
    "syntax error",
)


def rand_suffix(length: int = 6) -> str:
    """Return a random lowercase alphanumeric identifier suffix."""
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))


def print_pass(msg: str) -> None:
    """Print a standardized passing step banner."""
    print(f"  [PASS] {msg}")


def print_fail(msg: str) -> None:
    """Print a standardized failure banner and abort the test process cleanly."""
    print(f"  [FAIL] {msg}")
    sys.exit(1)


def _resolve_url(path: str, base_url: str, api_prefix: bool = False) -> str:
    """Resolve a path relative to either `base_url` or `{base_url}/api/v2`."""
    if path.startswith("http://") or path.startswith("https://"):
        return path
    if api_prefix:
        return f"{base_url.rstrip('/')}/api/v2{path}"
    return f"{base_url.rstrip('/')}{path}"


def http_raw(
    method: str,
    path: str,
    body=None,
    headers=None,
    raw_bytes: bytes | None = None,
    base_url: str = BASE_URL,
    api_prefix: bool = False,
    timeout: int = 20,
) -> tuple[int, dict[str, str], bytes]:
    """Execute an HTTP request and return `(status_code, headers_dict, body_bytes)`.

    HTTP error responses (4xx/5xx) are caught and returned cleanly with their
    status code, response headers, and error payload bytes.
    """
    hdrs = dict(headers or {})
    data = raw_bytes
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    url = _resolve_url(path, base_url, api_prefix=api_prefix)
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers), err.read()


def _decode_json_or_text(raw_bytes: bytes, fallback_empty: bool = False):
    """Decode response bytes as JSON when valid, otherwise UTF-8 text."""
    text = raw_bytes.decode("utf-8", errors="replace")
    if fallback_empty and not text.strip():
        return {}
    try:
        return json.loads(text)
    except Exception:
        return {} if fallback_empty else text


def request_json_tuple(
    method: str,
    path: str,
    data=None,
    token: str | None = None,
    base_url: str = BASE_URL,
    include_headers: bool = False,
    timeout: int = 20,
):
    """Execute an HTTP JSON request returning `(status, decoded_body)` or `(status, decoded_body, headers)`."""
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        status, resp_headers, raw = http_raw(
            method,
            path,
            body=data,
            headers=headers,
            base_url=base_url,
            timeout=timeout,
        )
        decoded = _decode_json_or_text(raw)
        if include_headers:
            return status, decoded, resp_headers
        return status, decoded
    except Exception as err:
        payload = {"error": str(err)}
        if include_headers:
            return 500, payload, {}
        return 500, payload


def api_json(
    path: str,
    method: str = "GET",
    data=None,
    token: str | None = None,
    lang: str | None = None,
    expected_status: int | None = 200,
    include_status_code: bool = False,
    base_url: str = BASE_URL,
    timeout: int = 20,
):
    """Send an API v2 request and validate the expected HTTP status code.

    If `expected_status` is provided and mismatches, calls [`print_fail`].
    When `include_status_code` is True and the parsed JSON is a dict, injects
    `"status_code"` for compact caller assertions.
    """
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if lang:
        headers["Accept-Language"] = lang

    try:
        status, _, raw_bytes = http_raw(
            method,
            path,
            body=data,
            headers=headers,
            base_url=base_url,
            api_prefix=path.startswith("/"),
            timeout=timeout,
        )
    except Exception as err:
        print_fail(f"{method} {path} network error: {err}")

    if expected_status is not None and status != expected_status:
        raw_text = raw_bytes.decode("utf-8", errors="replace")
        print_fail(f"{method} {path} expected {expected_status}, got {status}: {raw_text}")

    raw_text = raw_bytes.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(raw_text) if raw_text.strip() else {}
    except Exception:
        parsed = {"raw": raw_text, "status_code": status, "error": raw_text}

    if include_status_code and isinstance(parsed, dict):
        parsed["status_code"] = status
    return parsed


def http_bytes(
    path: str,
    token: str | None = None,
    expected_status: int = 200,
    api_prefix: bool = True,
    base_url: str = BASE_URL,
    timeout: int = 20,
) -> tuple[str, bytes]:
    """Fetch binary response bytes and return `(content_type, body_bytes)`."""
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    status, resp_headers, raw = http_raw(
        "GET",
        path,
        headers=headers,
        base_url=base_url,
        api_prefix=api_prefix,
        timeout=timeout,
    )
    assert status == expected_status, f"Expected {expected_status}, got {status}"
    content_type = resp_headers.get("Content-Type") or resp_headers.get("content-type") or ""
    return content_type, raw


def post_multipart(
    path: str,
    fields=None,
    files=None,
    token: str | None = None,
    expected_status: int | None = 200,
    api_prefix: bool = True,
    include_status_code: bool = True,
    base_url: str = BASE_URL,
    timeout: int = 20,
):
    """Submit a `multipart/form-data` POST request with optional text fields and files.

    `fields` accepts iterable `(name, value)` pairs; `files` accepts iterable
    `(field_name, filename, content_type, data_bytes)` tuples.
    """
    boundary = f"----TyyojBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for k, v in fields or []:
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        chunks.append(f"{v}\r\n".encode("utf-8"))
    for field_name, filename, content_type, data_bytes in files or []:
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode(
                "utf-8"
            )
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        chunks.append(data_bytes + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(chunks)

    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        status, _, raw_bytes = http_raw(
            "POST",
            path,
            raw_bytes=body,
            headers=headers,
            base_url=base_url,
            api_prefix=api_prefix,
            timeout=timeout,
        )
    except Exception as err:
        print_fail(f"POST {path} network error: {err}")

    raw_text = raw_bytes.decode("utf-8", errors="replace")
    if expected_status is not None and status != expected_status:
        print_fail(f"POST {path} HTTP {status} (expected {expected_status}): {raw_text}")

    try:
        parsed = json.loads(raw_text)
    except Exception:
        parsed = {"raw": raw_text, "error": raw_text}

    if include_status_code and isinstance(parsed, dict):
        parsed["status_code"] = status
    return parsed


def assert_sanitized(payload, ctx: str, leaks=FORBIDDEN_LEAKS) -> None:
    """Assert that serialized error payload `payload` contains zero leaked internal terms."""
    txt = json.dumps(payload).lower()
    for term in leaks:
        if term in txt:
            print_fail(f"Internal error term '{term}' leaked ({ctx}): {txt}")


def login(username: str, password: str, base_url: str = BASE_URL) -> str:
    """Authenticate an existing account and return its bearer session token."""
    status, data = request_json_tuple(
        "POST",
        "/api/auth/login",
        {"username": username, "password": password},
        base_url=base_url,
    )
    tok = data.get("token") if isinstance(data, dict) else None
    if not tok and isinstance(data, dict) and isinstance(data.get("data"), dict):
        tok = data["data"].get("token")
    if status != 200 or not tok:
        print_fail(f"Login failed for {username}: HTTP {status} {data}")
    return str(tok)


def register_temp_user(
    username: str,
    password: str,
    email: str | None = None,
    base_url: str = BASE_URL,
    check_status: bool = True,
):
    """Create a fresh account via `/api/auth/register` and return `(status, response_json)`."""
    status, data = request_json_tuple(
        "POST",
        "/api/auth/register",
        {
            "username": username,
            "email": email or f"{username}@tyyoj.org",
            "password": password,
        },
        base_url=base_url,
    )
    if check_status and status not in (200, 201):
        print_fail(f"Registration failed for {username}: HTTP {status} {data}")
    return status, data


def _extract_db_name(db_url: str) -> str:
    parsed = urllib.parse.urlparse(db_url)
    return (parsed.path or "").lstrip("/").split("?")[0].strip()


def assert_non_production_target(base_url: str | None = None, check_remote: bool = True) -> None:
    """Abort immediately if env vars or target `/api/health` indicate production."""
    if os.environ.get("TYYOJ_ENV", "").strip().lower() in ("production", "prod"):
        print_fail("ABORT: Automated tests refuse to run with TYYOJ_ENV=production")
    if os.environ.get("NODE_ENV", "").strip().lower() == "production":
        print_fail("ABORT: Automated tests refuse to run with NODE_ENV=production")

    for var_name in ("TYYOJ_DATABASE_URL", "DATABASE_URL"):
        db_url = os.environ.get(var_name, "").strip()
        if db_url:
            db_name = _extract_db_name(db_url)
            if db_name != "tyyoj_test":
                print_fail(
                    f"ABORT: {var_name} targets non-test database '{db_name}' (must target 'tyyoj_test')"
                )

    target = (base_url or BASE_URL).rstrip("/")
    if check_remote and os.environ.get("TYYOJ_SKIP_HEALTH_GUARD", "0") != "1":
        try:
            with urllib.request.urlopen(f"{target}/api/health", timeout=2) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                env_val = str(data.get("environment", "")).strip().lower()
                if env_val == "production":
                    print_fail(f"ABORT: Target {target}/api/health reports environment='production'")
        except Exception:
            pass


if os.environ.get("TYYOJ_IMPORT_NO_GUARD", "0") != "1":
    assert_non_production_target()
