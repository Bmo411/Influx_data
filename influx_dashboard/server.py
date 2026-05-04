import argparse
import base64
import csv
import datetime as dt
import hmac
import io
import json
import mimetypes
import os
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

DEFAULT_FIELDS = [
    "go",
    "ls",
    "ss",
    "gsp",
    "fsp",
    "t1",
    "t2",
    "cn",
    "run",
    "stp",
    "alm",
    "ht",
    "ml",
    "mo",
    "door",
    "event_seq",
    "packet_seq",
    "priority",
    "node_ts",
    "hub_received_ts",
]

TAG_FILTERS = ("plant_id", "hub_id", "node_id", "event_type", "clock_quality")
META_COLUMNS = {"", "result", "table", "_start", "_stop", "_measurement"}
FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
RANGE_RE = re.compile(r"^-\d+[smhdw]$")


class DashboardError(Exception):
    status = HTTPStatus.BAD_REQUEST


class ConfigError(DashboardError):
    status = HTTPStatus.SERVICE_UNAVAILABLE


def safe_print(message):
    try:
        if sys.stdout:
            print(message)
    except (AttributeError, OSError, ValueError):
        pass


@dataclass(frozen=True)
class DashboardConfig:
    influx_url: str
    influx_token: str
    influx_org: str
    influx_bucket: str
    influx_measurement: str
    default_window: str
    default_fields: list[str]
    query_limit: int
    poll_seconds: float
    auth_user: str
    auth_password: str

    @property
    def missing(self):
        checks = {
            "INFLUX_URL": self.influx_url,
            "INFLUX_TOKEN": self.influx_token,
            "INFLUX_ORG": self.influx_org,
            "INFLUX_BUCKET": self.influx_bucket,
        }
        return [name for name, value in checks.items() if not value]

    @property
    def configured(self):
        return not self.missing

    def safe_dict(self):
        return {
            "ok": self.configured,
            "missing": self.missing,
            "auth_enabled": self.auth_enabled,
            "influx_url": self.influx_url,
            "influx_org": self.influx_org,
            "influx_bucket": self.influx_bucket,
            "influx_measurement": self.influx_measurement,
            "default_window": self.default_window,
            "default_fields": self.default_fields,
            "query_limit": self.query_limit,
            "poll_seconds": self.poll_seconds,
        }

    @property
    def auth_enabled(self):
        return bool(self.auth_user and self.auth_password)


def load_env_file(path):
    if not path or not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def int_from_env(name, default, lower, upper):
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(lower, min(value, upper))


def float_from_env(name, default, lower, upper):
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(lower, min(value, upper))


def fields_from_env(name):
    raw = os.environ.get(name, "")
    fields = [item.strip() for item in raw.split(",") if item.strip()]
    return clean_fields(fields) or DEFAULT_FIELDS


def config_from_env(args):
    default_window = os.environ.get("DASHBOARD_DEFAULT_WINDOW", "-15m").strip()
    if not RANGE_RE.match(default_window):
        default_window = "-15m"

    return DashboardConfig(
        influx_url=os.environ.get("INFLUX_URL", "").rstrip("/"),
        influx_token=os.environ.get("INFLUX_TOKEN", ""),
        influx_org=os.environ.get("INFLUX_ORG", ""),
        influx_bucket=os.environ.get("INFLUX_BUCKET", ""),
        influx_measurement=os.environ.get("INFLUX_MEASUREMENT", "plc_events"),
        default_window=default_window,
        default_fields=fields_from_env("DASHBOARD_DEFAULT_FIELDS"),
        query_limit=args.limit or int_from_env("DASHBOARD_QUERY_LIMIT", 500, 1, 5000),
        poll_seconds=args.interval or float_from_env("DASHBOARD_POLL_SECONDS", 2, 1, 60),
        auth_user=os.environ.get("DASHBOARD_BASIC_AUTH_USER", ""),
        auth_password=os.environ.get("DASHBOARD_BASIC_AUTH_PASSWORD", ""),
    )


def clean_fields(fields):
    seen = set()
    cleaned = []
    for field in fields:
        if FIELD_RE.match(field) and field not in seen:
            cleaned.append(field)
            seen.add(field)
    return cleaned


def flux_string(value):
    return json.dumps(str(value))


def validate_window(value):
    if not RANGE_RE.match(value):
        raise DashboardError("El rango debe tener formato como -5m, -1h o -7d.")
    return value


def validate_limit(value, default):
    if value is None or value == "":
        return default
    try:
        parsed = int(value)
    except ValueError as exc:
        raise DashboardError("El limite debe ser un numero entero.") from exc
    return max(1, min(parsed, 5000))


def request_options(config, query):
    values = urllib.parse.parse_qs(query)
    fields = clean_fields(
        ",".join(values.get("fields", [])).split(",")
        if "fields" in values
        else config.default_fields
    )
    if not fields:
        fields = config.default_fields

    options = {
        "window": validate_window(values.get("window", [config.default_window])[0]),
        "limit": validate_limit(values.get("limit", [None])[0], config.query_limit),
        "fields": fields,
        "measurement": values.get("measurement", [config.influx_measurement])[0].strip()
        or config.influx_measurement,
    }

    for tag in TAG_FILTERS:
        options[tag] = values.get(tag, [""])[0].strip()

    return options


def build_flux_query(config, options):
    field_list = ", ".join(flux_string(field) for field in options["fields"])
    lines = [
        f"from(bucket: {flux_string(config.influx_bucket)})",
        f"  |> range(start: {options['window']})",
        f"  |> filter(fn: (r) => r._measurement == {flux_string(options['measurement'])})",
        f"  |> filter(fn: (r) => contains(value: r._field, set: [{field_list}]))",
    ]

    for tag in TAG_FILTERS:
        value = options.get(tag)
        if value:
            lines.append(f"  |> filter(fn: (r) => r.{tag} == {flux_string(value)})")

    lines.extend(
        [
            '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")',
            '  |> sort(columns: ["_time"], desc: true)',
            f"  |> limit(n: {options['limit']})",
        ]
    )
    return "\n".join(lines)


def query_influx(config, flux_query):
    if not config.configured:
        raise ConfigError("Faltan variables: " + ", ".join(config.missing))

    query = urllib.parse.urlencode({"org": config.influx_org})
    request = urllib.request.Request(
        f"{config.influx_url}/api/v2/query?{query}",
        data=flux_query.encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Token {config.influx_token}",
            "Accept": "application/csv",
            "Content-Type": "application/vnd.flux",
            "User-Agent": "LoRaNodesHubDashboard/1.0",
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise ConfigError(f"InfluxDB HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise ConfigError(f"No se pudo conectar a InfluxDB: {exc.reason}") from exc


def parse_influx_csv(text):
    clean_lines = [
        line
        for line in io.StringIO(text)
        if line.strip() and not line.startswith("#")
    ]
    if not clean_lines:
        return []

    reader = csv.DictReader(clean_lines)
    records = []
    for row in reader:
        if row.get("error"):
            raise ConfigError(row.get("error"))
        if not row.get("_time") or row.get("_time") == "_time":
            continue

        tags = {}
        fields = {}
        for key, value in row.items():
            if key in META_COLUMNS or key == "_time" or value in (None, ""):
                continue
            if key in TAG_FILTERS:
                tags[key] = value
            elif not key.startswith("_"):
                fields[key] = coerce_value(value)

        records.append(
            {
                "time": row["_time"],
                "timestamp_ms": iso_to_epoch_ms(row["_time"]),
                "tags": tags,
                "fields": fields,
            }
        )
    return records


def coerce_value(value):
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    try:
        if re.match(r"^-?\d+$", value):
            return int(value)
        return float(value)
    except ValueError:
        return value


def iso_to_epoch_ms(value):
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return int(parsed.timestamp() * 1000)


def points_payload(config, query):
    options = request_options(config, query)
    flux_query = build_flux_query(config, options)
    csv_text = query_influx(config, flux_query)
    records = parse_influx_csv(csv_text)
    return {
        "ok": True,
        "queried_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "options": options,
        "records": records,
    }


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "LoRaInfluxDashboard/1.0"
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        try:
            if parsed.path == "/healthz":
                self.send_json(
                    {
                        "ok": True,
                        "configured": self.server.config.configured,
                        "auth_enabled": self.server.config.auth_enabled,
                    }
                )
                return

            if not self.is_authorized():
                self.send_auth_required()
                return

            if parsed.path == "/":
                self.serve_static("index.html")
            elif parsed.path.startswith("/static/"):
                self.serve_static(parsed.path.removeprefix("/static/"))
            elif parsed.path == "/api/config":
                self.send_json(self.server.config.safe_dict())
            elif parsed.path == "/api/points":
                self.send_json(points_payload(self.server.config, parsed.query))
            elif parsed.path == "/api/stream":
                self.stream_points(parsed.query)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        except DashboardError as exc:
            self.send_json({"ok": False, "error": str(exc)}, status=exc.status)
        except BrokenPipeError:
            return
        except Exception as exc:  # Keep the dashboard alive on unexpected query errors.
            self.send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_HEAD(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/healthz":
            self.send_response(HTTPStatus.OK)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if not self.is_authorized():
            self.send_auth_required(head_only=True)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def is_authorized(self):
        config = self.server.config
        if not config.auth_enabled:
            return True

        header = self.headers.get("Authorization", "")
        prefix = "Basic "
        if not header.startswith(prefix):
            return False

        try:
            decoded = base64.b64decode(header[len(prefix) :], validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return False

        user, separator, password = decoded.partition(":")
        if not separator:
            return False

        return hmac.compare_digest(user, config.auth_user) and hmac.compare_digest(
            password, config.auth_password
        )

    def send_auth_required(self, head_only=False):
        body = b"Authentication required"
        self.send_response(HTTPStatus.UNAUTHORIZED)
        self.send_header("WWW-Authenticate", 'Basic realm="LoRa Influx Monitor"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "0" if head_only else str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def serve_static(self, relative_path):
        path = (STATIC_DIR / relative_path).resolve()
        if not str(path).startswith(str(STATIC_DIR.resolve())) or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        body = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{mime_type}; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def stream_points(self, query):
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        interval = max(1, float(self.server.config.poll_seconds))
        while True:
            try:
                payload = points_payload(self.server.config, query)
                self.write_sse("points", payload)
            except DashboardError as exc:
                self.write_sse("dashboard-error", {"ok": False, "error": str(exc)})
            self.wfile.flush()
            time.sleep(interval)

    def write_sse(self, event, payload):
        message = f"event: {event}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"
        self.wfile.write(message.encode("utf-8"))

    def send_json(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        safe_print(f"[dashboard] {self.address_string()} - {fmt % args}")


def parse_args():
    parser = argparse.ArgumentParser(description="LoRa InfluxDB realtime dashboard.")
    parser.add_argument("--host", default=os.environ.get("DASHBOARD_HOST", os.environ.get("HOST", "127.0.0.1")))
    parser.add_argument("--port", type=int, default=int_from_env("PORT", 8080, 1, 65535))
    parser.add_argument("--env-file", type=Path, default=BASE_DIR / ".env")
    parser.add_argument("--interval", type=float, default=None)
    parser.add_argument("--limit", type=int, default=None)
    return parser.parse_args()


def main():
    args = parse_args()
    load_env_file(args.env_file)
    config = config_from_env(args)

    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    server.config = config
    safe_print(f"Dashboard: http://{args.host}:{args.port}")
    if not config.configured:
        safe_print("Faltan variables para consultar InfluxDB: " + ", ".join(config.missing))
    server.serve_forever()


if __name__ == "__main__":
    main()
