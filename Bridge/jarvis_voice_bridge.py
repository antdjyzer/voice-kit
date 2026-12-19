#!/usr/bin/env python3
"""Authenticated LAN bridge from Jarvis voice clients to OpenClaw.

The bridge never accepts an OpenAI key. It owns only the local OpenClaw hop and
the verified Home Assistant fast lane. Secrets are loaded from macOS Keychain.
"""

from __future__ import annotations

import argparse
import sys
import sqlite3
from contextlib import closing
import light_commands
import voice_jobs
from collections import deque, OrderedDict
import hashlib
import hmac
import json
import os
import re
import ssl
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen


APP_NAME = "Jarvis Voice Bridge"
TOKEN_SERVICE = "ai.openclaw.jarvis-voice-bridge"
TOKEN_ACCOUNT = "client-token"
OPENAI_KEY_SERVICE = "ai.openclaw.jarvis-voice-key"
OPENAI_KEY_ACCOUNT = "openai-api-key"
MAX_BODY_BYTES = 64 * 1024
CONTEXT_TTL_SECONDS = 120
SHARED_CONTEXT_RECORDS = 12
UNVERIFIED_HOME = "I couldn't verify the home command. Check the device before asking again."
REPO_ROOT = Path(__file__).resolve().parent.parent
FAST_HOME = (
    Path(__file__).with_name("fast_home.py")
    if Path(__file__).with_name("fast_home.py").exists()
    else REPO_ROOT / "Shared" / "fast_home.py"
)
DEFAULT_LOG = Path.home() / "Library" / "Logs" / "Jarvis" / "bridge.jsonl"
# A checkout serves Website directly. Deployments assemble the tested assets
# beside the Bridge so that the website can be updated independently.
WEB_ROOT = REPO_ROOT / "Website" / "public"
if not WEB_ROOT.is_dir():
    WEB_ROOT = Path(__file__).with_name("web")
PAIRING_PATH = Path(__file__).with_name("web-pairing.json")
TRACE_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
TRACE_EVENTS = frozenset({
    "session_started", "delegation_created", "response_created", "tool_selected", "response_completed",
    "tool_request", "tool_result", "tool_output_sent", "response_continued",
    "result_ready", "result_queued", "result_recovered", "narration_ack",
})
sys.path.insert(0, str(Path(__file__).parent if Path(__file__).with_name("calendar_today.py").exists()
                       else REPO_ROOT / "Shared"))
import calendar_today
from voice.family import CalendarSession

from voice import load_voice, HANDLERS
from voice.access import Access, DATA

VOICE_CONFIG = load_voice("website")
ALLOWED_TOOLS = frozenset(tool["name"] for tool in VOICE_CONFIG["responses"]["tools"])
TOOL_ROUTES = {"/api/calendar/query": "family_calendar", "/delegate": "ask_henry"}


def trace_ids(values: dict) -> dict[str, str]:
    """Keep provider identifiers in audit metadata; never copy request text."""
    return {key: value for key in ("voice_session_id", "delegation_id", "response_id", "call_id")
            if isinstance(value := values.get(key), str) and TRACE_ID.fullmatch(value)}


@dataclass(frozen=True)
class HomeCommand:
    action: str
    entity_id: str
    room_name: str
    brightness: int | None = None
    device_name: str = "lights"


ROOMS = (
    (("sofa",), "sofa", "switch.sample_sofa"),
    (("office",), "office", "light.office"),
    (("living room", "lounge"), "living room", "light.living_room"),
    (("dining",), "dining room", "light.dining"),
    (("kitchen",), "kitchen", "light.kitchen"),
    (("student",), "Student's room", "light.students_room"),
    (("guest",), "Guest's room", "light.guests_room"),
    (("loft",), "loft", "light.loft"),
    (("bathroom",), "bathroom", "light.sample_bathroom"),
    (("porch",), "porch", "light.porch"),
)


def keychain_password(service: str, account: str) -> str:
    value = subprocess.check_output(
        ["/usr/bin/security", "find-generic-password", "-w", "-s", service, "-a", account],
        text=True,
        stderr=subprocess.DEVNULL,
    ).strip()
    if not value:
        raise RuntimeError(f"Missing Keychain value for {service}/{account}")
    return value


def _home_action(value: str, brightness: int | None) -> str | None:
    if any(token in value for token in ("turn on", "switch on", "lights on")):
        return "on"
    if any(token in value for token in ("turn off", "switch off", "lights off")):
        return "off"
    if any(token in value for token in ("state", "status", "are the", "is the")):
        return "status"
    if brightness is not None and any(token in value for token in ("dim", "brightness", "set")):
        return "on"
    return None


def parse_home_commands(message: str, fallback: HomeCommand | None) -> tuple[HomeCommand, ...]:
    value = message.lower()
    percent_match = re.search(r"\b([1-9][0-9]?|100)\s*(?:%|percent)\b", value)
    brightness = int(percent_match.group(1)) if percent_match else None
    action = _home_action(value, brightness)
    if action is None:
        return ()

    bathroom_fan = "bathroom" in value and "fan" in value
    wants_light = "light" in value or "lamp" in value
    if bathroom_fan:
        commands: list[HomeCommand] = []
        if wants_light:
            commands.append(HomeCommand(action, "light.sample_bathroom", "bathroom", brightness))
        commands.append(HomeCommand(action, "switch.sample_fan", "bathroom", None, "fan"))
        return tuple(commands)
    # Other fans need normal specialist routing until their exact entities are known.
    if "fan" in value:
        return ()

    light_reference = "light" in value or "lamp" in value
    explicit_action = any(token in value for token in ("turn on", "switch on", "turn off", "switch off"))
    named_room = any(token in value for tokens, _room_name, _entity_id in ROOMS for token in tokens)
    contextual = fallback is not None and any(
        token in value for token in ("them", "those", "brighter", "dimmer", "dim ", "brightness")
    )
    if not (light_reference or contextual or (explicit_action and named_room)):
        return ()

    for tokens, room_name, entity_id in ROOMS:
        if any(token in value for token in tokens):
            return (HomeCommand(action, entity_id, room_name, brightness),)
    if fallback is None:
        return ()
    return (HomeCommand(action, fallback.entity_id, fallback.room_name, brightness,
                        fallback.device_name),)


def parse_home_command(message: str, fallback: HomeCommand | None) -> HomeCommand | None:
    """Compatibility helper for callers that only support one fast-lane device."""
    commands = parse_home_commands(message, fallback)
    return commands[0] if len(commands) == 1 else None


class ContextStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: dict[str, tuple[float, HomeCommand]] = {}

    def get(self, client_id: str) -> HomeCommand | None:
        with self._lock:
            item = self._values.get(client_id)
            if item is None:
                return None
            timestamp, command = item
            if time.monotonic() - timestamp > CONTEXT_TTL_SECONDS:
                self._values.pop(client_id, None)
                return None
            return command

    def set(self, client_id: str, command: HomeCommand) -> None:
        with self._lock:
            self._values[client_id] = (time.monotonic(), command)


@dataclass
class DelegationRecord:
    request_id: str
    delegation_id: str
    latest: str
    status: str = "pending"
    reply: str = ""
    duration_ms: int | None = None
    acknowledged: bool = False


class DelegationStore:
    """Shared context and undelivered callback state for all warm workers."""

    def __init__(self, max_records: int = SHARED_CONTEXT_RECORDS) -> None:
        self._lock = threading.Lock()
        self._max_records = max_records
        self._values: dict[str, deque[DelegationRecord]] = {}

    def begin(self, client_id: str, request_id: str, delegation_id: str, latest: str) -> None:
        with self._lock:
            records = self._values.setdefault(client_id, deque(maxlen=self._max_records))
            records.append(DelegationRecord(request_id, delegation_id, latest))

    def finish(
        self, client_id: str, request_id: str, status: str, reply: str,
        duration_ms: int | None = None,
    ) -> None:
        with self._lock:
            for record in self._values.get(client_id, ()):
                if record.request_id == request_id:
                    record.status = status
                    record.reply = reply
                    record.duration_ms = duration_ms
                    return

    def shared_context(self, client_id: str, current_request_id: str) -> str:
        with self._lock:
            records = list(self._values.get(client_id, ()))
        lines = []
        for record in records:
            if record.request_id == current_request_id:
                continue
            request = record.latest.replace("\n", " ").strip()[:500]
            if record.status == "pending":
                lines.append(f"- Pending sibling request: {request}")
            else:
                reply = record.reply.replace("\n", " ").strip()[:1200]
                lines.append(f"- Completed sibling request: {request} -> {reply}")
        return "\n".join(lines)[-8000:]

    def pending_results(self, client_id: str) -> list[dict[str, object]]:
        with self._lock:
            return [
                {
                    "request_id": record.request_id,
                    "delegation_id": record.delegation_id,
                    "status": record.status,
                    "reply": record.reply,
                    "duration_ms": record.duration_ms,
                }
                for record in self._values.get(client_id, ())
                if record.status in ("completed", "failed", "unverified") and not record.acknowledged
            ]

    def acknowledge(self, client_id: str, request_ids: list[str]) -> None:
        wanted = set(request_ids)
        with self._lock:
            for record in self._values.get(client_id, ()):
                if record.request_id in wanted:
                    record.acknowledged = True


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def write(self, **fields: object) -> None:
        record = {"timestamp": datetime.now(timezone.utc).isoformat(), **fields}
        with self._lock, self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_fast_home(command: HomeCommand) -> tuple[str, int]:
    started = time.monotonic()
    args = ["/usr/bin/python3", str(FAST_HOME), command.action, command.entity_id]
    if command.brightness is not None:
        args.append(str(command.brightness))
    completed = subprocess.run(args, capture_output=True, text=True, timeout=15, check=False)
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or "Home Assistant did not verify the command")
    payload = json.loads(completed.stdout)
    if payload.get("verified") is not True:
        raise RuntimeError(payload.get("error") or "Home Assistant did not verify the command")
    state = payload.get("state", "unknown")
    subject = f"{command.room_name} {command.device_name}"
    verb = "is" if command.device_name == "fan" else "are"
    if command.action == "status":
        text = f"Your {subject} {verb} {state}."
    elif command.action == "on" and command.brightness is not None:
        text = f"Your {subject} are on at {command.brightness} percent."
    else:
        text = f"Your {subject} {verb} {state}."
    return text, int((time.monotonic() - started) * 1000)


def run_fast_home_commands(commands: tuple[HomeCommand, ...]) -> tuple[str, int]:
    started = time.monotonic()
    replies = [run_fast_home(command)[0] for command in commands]
    if len(commands) == 2 and {command.device_name for command in commands} == {"lights", "fan"}:
        if all(command.action in ("on", "off") for command in commands):
            state = commands[0].action
            return f"Your bathroom lights and fan are {state}.", int((time.monotonic() - started) * 1000)
        return " ".join(replies), int((time.monotonic() - started) * 1000)
    return " ".join(replies), int((time.monotonic() - started) * 1000)


def is_parallel_safe_request(message: str) -> bool:
    value = message.lower()
    mutation_patterns = (
        r"\b(add|book|cancel|change|create|delete|edit|email|message|move|open|post|remove|reschedule|send|set|start|stop|update)\b",
        r"\b(?:dim|brighten)\b",
        r"\bturn\b[^.!?]{0,80}\b(?:on|off|up|down)\b",
        r"\bswitch\s+(?:on|off)\b",
        r"\bmark\s+.+\s+(?:done|complete)\b",
    )
    return not any(re.search(pattern, value) for pattern in mutation_patterns)


def light_results(client_id, ledger):
    if not ledger.exists():
        return []
    with closing(sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        lights = [dict(row) for row in db.execute("""SELECT id AS request_id, delegation AS delegation_id,
            status,reply FROM light_commands WHERE client=? AND acknowledged=0
            AND status NOT IN ('executing','queued','superseded') ORDER BY rowid""", (client_id,))]
        general = db.execute("""SELECT id AS request_id,delegation_id,status,reply FROM jobs
            WHERE device_id=? AND delivery='pending' AND status IN ('completed','failed','needs_clarification')
            ORDER BY created""", ('web:' + client_id,))
        return lights + [dict(row) for row in general]



class DelegationConflict(Exception):
    """An existing delegation cannot authorize a different action."""


class BridgeState:
    def family_session(self, who, session_id):
        # Only keep opaque event references for the requesting device and voice session.
        if not session_id:
            raise ValueError("Calendar query needs a voice session")
        key = (who.device, who.profile, session_id)
        with self.calendar_lock:
            now = time.monotonic()
            while self.calendar_sessions and next(iter(self.calendar_sessions.values()))[0] < now - 1800:
                self.calendar_sessions.popitem(last=False)
            previous = self.calendar_sessions.pop(key, None)
            session = previous[1] if previous else CalendarSession()
            self.calendar_sessions[key] = (now, session)
            if len(self.calendar_sessions) > 64:
                self.calendar_sessions.popitem(last=False)
            return session

    @property
    def ledger(self) -> Path:
        live = light_commands.DB
        if self.access.environment == 'staging':
            return live.parents[1] / 'Staging' / 'Echo' / live.name
        return live

    def __init__(self, token: str, log_path: Path, access=None, *, prefetch_calendar=False) -> None:
        self.calendar_sessions = OrderedDict()
        self.calendar_lock = threading.Lock()
        self.prefetch_calendar = prefetch_calendar
        self.access = access or Access(log_path.parent / "access", "live")
        self.token = token
        self.contexts = ContextStore()
        self.delegations = DelegationStore()
        self.results_path = log_path.parent / 'web-results.sqlite3'
        with closing(sqlite3.connect(self.results_path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS results
                (id TEXT PRIMARY KEY,client TEXT,delegation TEXT,status TEXT,reply TEXT)""")
            # Keep old, undelivered results readable. New home receipts survive ACK.
            db.execute("""CREATE TABLE IF NOT EXISTS home_receipts (
                id TEXT PRIMARY KEY, client TEXT NOT NULL, delegation TEXT NOT NULL,
                intent TEXT NOT NULL, status TEXT NOT NULL, reply TEXT NOT NULL DEFAULT '',
                duration_ms INTEGER, acknowledged INTEGER NOT NULL DEFAULT 0)""")
            # The previous process may have stopped between a device write and verification.
            db.execute("""UPDATE home_receipts SET status='unverified', reply=?
                          WHERE status='executing'""", (UNVERIFIED_HOME,))
            db.execute("""CREATE TABLE IF NOT EXISTS tool_metadata
                (request_id TEXT PRIMARY KEY, client_id TEXT NOT NULL,
                 delegation_id TEXT, response_id TEXT, call_id TEXT)""")
        self.results_path.chmod(0o600)
        self.audit = AuditLog(log_path)
        self.pairing_lock = threading.Lock()
        self.action_lock = threading.Lock()

    def admit_web(self, identity: str, client: str, delegation: str, scope: str, latest: str,
                  transcript: str, commands: tuple[HomeCommand, ...]) -> tuple[str, bool]:
        """Reserve a route before any external call, including across concurrent retries."""
        intent = hashlib.sha256(latest.encode()).hexdigest()
        # Serialize the receipt check with both queues. Release both databases
        # before invoking Home Assistant so concurrent callers can poll.
        with closing(sqlite3.connect(self.ledger)) as db, db:
            db.execute("ATTACH DATABASE ? AS web", (str(self.results_path),))
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT intent FROM web.home_receipts WHERE id=? AND client=?",
                               (identity, client)).fetchone()
            if prior:
                if prior[0] != intent:
                    raise DelegationConflict
                return "fast_home", False

            # Older builds assigned random IDs. Do not repeat an outstanding
            # command whose original intent cannot be established.
            if delegation and db.execute("SELECT 1 FROM web.results WHERE client=? AND delegation=?",
                                         (client, delegation)).fetchone():
                raise DelegationConflict
            lighting = light_commands.admit(db, identity, scope, latest, client=client, delegation=delegation)
            if commands:
                if not delegation:
                    raise ValueError("A delegation_id is required for home commands")
                if lighting or db.execute("SELECT 1 FROM jobs WHERE id=?", (identity,)).fetchone():
                    raise DelegationConflict
                db.execute("""INSERT INTO web.home_receipts(id,client,delegation,intent,status)
                              VALUES(?,?,?,?,'executing')""", (identity, client, delegation, intent))
                return "fast_home", True
            if lighting:
                return "light", False
            voice_jobs.begin(db, identity, latest, scope, delegation, transcript,
                             voice_jobs.is_read_only_request(latest), "web:" + client)
            return "voice_worker", False

    def home_receipt(self, client: str, identity: str) -> dict | None:
        with closing(sqlite3.connect(self.results_path)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("""SELECT id,status,reply,duration_ms FROM home_receipts
                                WHERE id=? AND client=?""", (identity, client)).fetchone()
            return dict(row) if row else None

    def execute_home(self, identity: str, client: str, delegation: str, latest: str,
                     commands: tuple[HomeCommand, ...], metadata: dict[str, str]) -> None:
        self.delegations.begin(client, identity, delegation, latest)
        error_type = None
        duration_ms = None
        try:
            self.remember_tool(client, identity, metadata)
            self.audit.write(request_id=identity, client_id=client, **metadata, route="fast_home",
                             tool="ask_henry" if "call_id" in metadata else None, parallel_safe=False,
                             latest=latest, home_commands=[asdict(command) for command in commands])
            with self.action_lock:
                focus = next((command for command in commands if command.device_name == "lights"), commands[0])
                self.contexts.set(client, focus)
                reply, duration_ms = run_fast_home_commands(commands)
            status = "completed"
        except Exception as error:
            # Even the first part of a compound command may already have taken effect.
            status, reply = "unverified", UNVERIFIED_HOME
            error_type = type(error).__name__
        with closing(sqlite3.connect(self.results_path)) as db, db:
            db.execute("""UPDATE home_receipts SET status=?,reply=?,duration_ms=?
                          WHERE id=? AND client=?""", (status, reply, duration_ms, identity, client))
        self.delegations.finish(client, identity, status, reply, duration_ms)
        self.audit.write(request_id=identity, route="fast_home", ok=status == "completed",
                         duration_ms=duration_ms, reply=reply, error_type=error_type)

    def remember_tool(self, client_id: str, request_id: str, metadata: dict[str, str]) -> None:
        if not metadata.get("call_id"):
            return
        with closing(sqlite3.connect(self.results_path)) as db, db:
            db.execute("""INSERT OR IGNORE INTO tool_metadata
                (request_id,client_id,delegation_id,response_id,call_id)
                VALUES(?,?,?,?,?)""", (request_id, client_id, metadata.get("delegation_id"),
                                metadata.get("response_id"), metadata["call_id"]))

    def result_metadata(self, client_id: str) -> dict[str, dict[str, str]]:
        with closing(sqlite3.connect(self.results_path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT request_id,delegation_id,response_id,call_id
                FROM tool_metadata WHERE client_id=?""", (client_id,))
            return {row["request_id"]: {key: row[key] for key in
                    ("delegation_id", "response_id", "call_id") if row[key]} for row in rows}

    def exchange_pairing_code(self, supplied: str) -> str | None:
        with self.pairing_lock:
            try:
                payload = json.loads(PAIRING_PATH.read_text())
                expected = str(payload["code"])
                expires = float(payload["expires"])
            except (FileNotFoundError, KeyError, ValueError, json.JSONDecodeError):
                return None
            if time.time() > expires or not hmac.compare_digest(supplied, expected):
                return None
            PAIRING_PATH.unlink(missing_ok=True)
            if "device" in payload:
                device = self.access.policy["devices"].get(payload["device"])
                if not device or device["interface"] != "browser" or device["profile"] != payload.get("profile"):
                    return None
                return self.access.issue(payload["device"])
            return self.token


class Handler(BaseHTTPRequestHandler):
    server_version = "JarvisVoiceBridge/1"

    @property
    def state(self) -> BridgeState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: object) -> None:
        return

    def _json(self, status: int, payload: dict[str, object]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        try:
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            # A lost HTTP response does not change a committed receipt.
            return

    def _bytes(self, status: int, data: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; media-src 'self' blob:; img-src 'self' data:",
        )
        self.end_headers()
        self.wfile.write(data)

    def _authorised(self) -> bool:
        supplied = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        self.who = self.state.access.identify(supplied, "website", self.state.token)
        return self.who is not None

    def _client(self):
        return self.state.access.environment + "-" + self.who.profile + "-" + self.who.device

    def do_GET(self) -> None:
        if os.environ.get('JARVIS_TEST_MODE') == '1' and self.path.startswith('/api/results?'):
            self._json(200, {'results': []})
            return
        if self.path in ("/", "/index.html"):
            self._serve_file(WEB_ROOT / "index.html", "text/html; charset=utf-8")
            return
        if self.path == "/app.js":
            self._serve_file(WEB_ROOT / "app.js", "text/javascript; charset=utf-8")
            return
        if self.path == "/build.json":
            self._serve_file(WEB_ROOT / "build.json", "application/json")
            return
        if self.path == "/manifest.webmanifest":
            self._serve_file(WEB_ROOT / "manifest.webmanifest", "application/manifest+json")
            return
        if self.path == "/ca.crt":
            ca_path = getattr(self.server, "ca_path", None)
            if ca_path:
                self._serve_file(Path(ca_path), "application/x-x509-ca-cert")
                return
        if self.path == "/health":
            self._json(200, {"ok": True, "service": APP_NAME,
                             "delegation_mode": "responses"})
            return
        if self.path.startswith("/api/results?"):
            if not self._authorised():
                self._json(401, {"error": "Unauthorised"})
                return
            if not self.who.owner:
                self._json(200, {"ok": True, "results": []})
                return
            client_id = self._client()
            if not client_id:
                self._json(400, {"error": "client_id is required"})
                return
            identity = parse_qs(urlparse(self.path).query).get('request_id', [''])[0]
            if identity:
                receipt = self.state.home_receipt(client_id, identity)
                if not receipt:
                    with closing(sqlite3.connect(self.state.ledger.as_uri() + '?mode=ro', uri=True)) as db:
                        db.row_factory = sqlite3.Row
                        row = db.execute("SELECT id,status,reply,evidence FROM light_commands WHERE id=? AND client=?",
                                         (identity,client_id)).fetchone()
                    receipt = dict(row) if row else voice_jobs.lookup(self.state.ledger, identity, 'web:' + client_id)
                if not receipt:
                    self._json(404, {"error":"Unknown request"})
                    return
                pending = receipt['status'] not in ('completed','failed','superseded','expired','clarify','needs_clarification','unverified')
                self._json(200, {"ok":True, "request_id":identity, "pending":pending,
                                 "reply":receipt['reply'], "result":receipt,
                                 **self.state.result_metadata(client_id).get(identity, {})})
                return
            with closing(sqlite3.connect(self.state.results_path)) as db:
                db.row_factory = sqlite3.Row
                retained = [dict(r) for r in db.execute("""SELECT id AS request_id, delegation AS delegation_id,
                    status, reply FROM results WHERE client=? ORDER BY rowid""", (client_id,))]
                retained.extend(dict(r) for r in db.execute("""SELECT id AS request_id,
                    delegation AS delegation_id, status, reply FROM home_receipts
                    WHERE client=? AND acknowledged=0 AND status!='executing' ORDER BY rowid""", (client_id,)))
            metadata = self.state.result_metadata(client_id)
            results = retained + light_results(client_id, self.state.ledger)
            for result in results:
                result.update(metadata.get(result["request_id"], {}))
            self._json(200, {
                "ok": True,
                "results": results,
            })
            return
        self._json(404, {"error": "Not found"})

    def _serve_file(self, path: Path, content_type: str) -> None:
        try:
            self._bytes(200, path.read_bytes(), content_type)
        except FileNotFoundError:
            self._json(404, {"error": "Not found"})

    def _origin_matches_host(self) -> bool:
        origin = self.headers.get("Origin", "")
        host = self.headers.get("Host", "")
        return not origin or origin in (f"http://{host}", f"https://{host}")

    def do_POST(self) -> None:
        if os.environ.get('JARVIS_TEST_MODE') == '1' and self.path in ('/delegate', '/api/results/ack'):
            self._json(503, {'error': 'OpenClaw actions are disabled in the test preview'})
            return
        if self.path not in (*TOOL_ROUTES, "/api/session", "/api/pair", "/api/results/ack", "/api/trace"):
            self._json(404, {"error": "Not found"})
            return
        if not self._origin_matches_host():
            self._json(403, {"error": "Unexpected origin"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_BODY_BYTES:
                raise ValueError("Invalid request size")
            body = json.loads(self.rfile.read(length))
            if self.path == "/api/pair":
                code = str(body.get("code", "")).strip()
                token = self.state.exchange_pairing_code(code)
                if not token:
                    self._json(401, {"error": "Pairing link is invalid or expired"})
                    return
                self._json(200, {"ok": True, "token": token})
                return
            if not self._authorised():
                self._json(401, {"error": "Unauthorised"})
                return
            if not isinstance(body, dict):
                raise ValueError("Expected an object")
            if self.path == "/api/results/ack" and not self.who.owner:
                self._json(403, {"error": "Owner only"})
                return
            tool = TOOL_ROUTES.get(self.path)
            if tool and tool not in self.who.tools:
                self._json(403, {"error": "Tool disabled"})
                return
            if self.path == "/api/trace":
                if not isinstance(body, dict) or set(body) - {
                    "event", "client_id", "voice_session_id", "delegation_id", "response_id",
                    "call_id", "tool", "request_id", "status",
                }:
                    raise ValueError("Invalid trace metadata")
                event = body.get("event")
                client_id = body.get("client_id")
                if (not isinstance(event, str) or event not in TRACE_EVENTS
                        or not isinstance(client_id, str) or not TRACE_ID.fullmatch(client_id)):
                    raise ValueError("Invalid trace metadata")
                for key in ("voice_session_id", "delegation_id", "response_id", "call_id", "request_id", "status"):
                    if key in body and (not isinstance(body[key], str) or not TRACE_ID.fullmatch(body[key])):
                        raise ValueError("Invalid trace metadata")
                if "tool" in body and body["tool"] not in HANDLERS:
                    raise ValueError("Invalid trace metadata")
                self.state.audit.write(route="voice_trace", **body)
                self._json(200, {"ok": True})
                return
            if self.path == "/api/session":
                self._create_live_session(body, self.state.access.session(self.who, "website"))
                return
            if tool == "family_calendar":
                metadata = trace_ids({
                    "voice_session_id": self.headers.get("X-Voice-Session-Id"),
                    "delegation_id": self.headers.get("X-Voice-Delegation-Id"),
                    "response_id": self.headers.get("X-Voice-Response-Id"),
                    "call_id": self.headers.get("X-Voice-Call-Id"),
                })
                session = self.state.family_session(self.who, metadata.get("voice_session_id"))
                try:
                    result = session.query(body, self.who.tools)
                except Exception as error:
                    self.state.audit.write(route=tool, ok=False,
                                           tool=tool, error_type=type(error).__name__,
                                           **metadata)
                    self._json(503, {"error": "Family calendar is unavailable"})
                    return
                self.state.audit.write(route=tool, ok=True,
                                       tool=tool, cache_hit=result["cache_hit"],
                                       elapsed_ms=result["elapsed_ms"],
                                       **metadata)
                self._json(200, {"ok": True, "result": result})
                return
            if self.path == "/api/results/ack":
                client_id = self._client()
                request_ids = body.get("request_ids", [])
                if not client_id or not isinstance(request_ids, list):
                    raise ValueError("client_id and request_ids are required")
                with closing(sqlite3.connect(self.state.ledger)) as db, db:
                    db.executemany("UPDATE jobs SET delivery='accepted' WHERE device_id=? AND id=? AND delivery='pending' AND status IN ('completed','failed','needs_clarification')",
                                   [('web:' + client_id, str(identity)[:128]) for identity in request_ids])
                    db.executemany('UPDATE light_commands SET acknowledged=1 WHERE client=? AND id=?',
                                   [(client_id, str(identity)[:128]) for identity in request_ids])
                with closing(sqlite3.connect(self.state.results_path)) as db, db:
                    db.executemany('DELETE FROM results WHERE client=? AND id=?',
                                   [(client_id, str(identity)[:128]) for identity in request_ids])
                    db.executemany("""UPDATE home_receipts SET acknowledged=1
                                      WHERE client=? AND id=? AND status!='executing'""",
                                   [(client_id, str(identity)[:128]) for identity in request_ids])
                    db.executemany('DELETE FROM tool_metadata WHERE client_id=? AND request_id=?',
                                   [(client_id, str(identity)[:128]) for identity in request_ids])
                self.state.delegations.acknowledge(
                    client_id, [str(value)[:128] for value in request_ids]
                )
                self._json(200, {"ok": True})
                return
            client_id = self._client()
            delegation_id = body.get("delegation_id", "")
            if not isinstance(delegation_id, str) or len(delegation_id) > 128:
                raise ValueError("Invalid delegation_id")
            delegation_id = delegation_id.strip()
            latest = str(body.get("latest", "")).strip()
            transcript = str(body.get("transcript", "")).strip()
            if not client_id or not latest:
                raise ValueError("client_id and latest are required")

            scope = 'web:' + client_id + ':' + str(body.get('voice_session_id', 'legacy'))[:128]
            identity = str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([client_id, delegation_id]))
                           if delegation_id else uuid.uuid4())
            tool_metadata = trace_ids(body)
            # Strict lighting requests always go to the verified light queue.
            commands = () if light_commands.parse(latest) else parse_home_commands(
                latest, self.state.contexts.get(client_id))
            if (len(commands) == 1
                    and commands[0].entity_id in light_commands.ROOMS.values()
                    and commands[0].action in ('on','off')):
                # Never turn an arbitrary prose substring into authority. Let the
                # normal voice worker handle negation, clauses and compound intent.
                commands = ()
            route, claimed = self.state.admit_web(identity, client_id, delegation_id, scope, latest,
                                                  transcript, commands)
            if route == "fast_home":
                if claimed:
                    self.state.execute_home(identity, client_id, delegation_id, latest, commands, tool_metadata)
                receipt = self.state.home_receipt(client_id, identity)
                pending = receipt["status"] == "executing"
                self._json(202 if pending else 200, {
                    "ok": True, "request_id": identity, "route": route, "pending": pending,
                    "reply": receipt["reply"], "duration_ms": receipt["duration_ms"], "result": receipt,
                })
                return
            lighting = route == "light"
            self.state.remember_tool(client_id, identity, tool_metadata)
            self.state.audit.write(route=route, tool="ask_henry" if "call_id" in tool_metadata else None,
                                   request_id=identity, client_id=client_id,
                                   **tool_metadata)
            deadline = time.monotonic() + (0 if body.get("async_result") is True else 150)
            while time.monotonic() < deadline:
                receipt = (light_commands.result(self.state.ledger, identity) if lighting else
                           voice_jobs.lookup(self.state.ledger, identity, 'web:' + client_id))
                if receipt['status'] in ('completed','failed','needs_clarification','clarify','superseded','expired','unverified'):
                    self._json(200, {"ok":True, "request_id":identity, "route":route,
                                     "reply":receipt['reply'], "result":receipt})
                    return
                time.sleep(.25)
            self._json(202, {"ok":True, "request_id":identity, "route":route,
                             "pending":True, "reply":"Your request is still awaiting a result."})
            return
        except DelegationConflict:
            self._json(409, {"error": "This delegation_id has already been used for another request"})
        except (ValueError, json.JSONDecodeError) as error:
            self._json(400, {"error": str(error)})
        except Exception as error:
            self.state.audit.write(ok=False, error=str(error))
            self._json(500, {"error": str(error)})

    def _create_live_session(self, body: dict[str, object], config: dict) -> None:
        sdp = body.get("sdp")
        if not isinstance(sdp, str) or not sdp.strip():
            raise ValueError("An SDP offer is required")
        if getattr(self.state, "prefetch_calendar", False):
            calendar_today.prefetch({tool["name"] for tool in config["responses"]["tools"]})
        api_key = getattr(self.server, "demo_key", None) or keychain_password(OPENAI_KEY_SERVICE, OPENAI_KEY_ACCOUNT)
        voice = config["live"]
        payload = {
            "session": {
                "model": voice["model"],
                "instructions": voice["instructions"],
                "audio": {"output": {"voice": voice["voice"]}},
                "delegation": {"type": "responses", "responses": config["responses"]},
            },
            "transport": {"type": "webrtc", "sdp": sdp},
        }
        if not config["responses"]["tools"]:
            del payload["session"]["delegation"]
        request = Request(
            "https://api.openai.com/v1/live/sessions",
            data=json.dumps(payload).encode(),
            method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "OpenAI-Safety-Identifier": "jarvis-voice-web",
            },
        )
        try:
            with urlopen(request, timeout=25) as response:
                result = json.loads(response.read())
        except HTTPError as error:
            if getattr(self.server, "demo_key", None):
                raise RuntimeError(f"Voice provider returned HTTP {error.code}. Check key and model access.") from None
            detail = error.read().decode(errors="replace")
            raise RuntimeError(f"GPT-Live session creation failed ({error.code}): {detail[:500]}")
        self.state.audit.write(route="live_session", ok=True)
        self._json(201, result)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--https-port", type=int, default=18766)
    parser.add_argument("--cert", type=Path)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--ca", type=Path)
    parser.add_argument("--environment", choices=["staging", "live"], default="live")
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG)
    args = parser.parse_args()
    token = os.environ.get("JARVIS_VOICE_BRIDGE_TOKEN") or keychain_password(TOKEN_SERVICE, TOKEN_ACCOUNT)
    preview = os.getenv("JARVIS_TEST_MODE") == "1"
    access = Access(args.log.parent / "access" if preview else DATA, args.environment)
    state = BridgeState(token, args.log, access, prefetch_calendar=not preview)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.state = state  # type: ignore[attr-defined]
    server.ca_path = args.ca  # type: ignore[attr-defined]
    if args.cert and args.key:
        secure_server = ThreadingHTTPServer((args.host, args.https_port), Handler)
        secure_server.state = state  # type: ignore[attr-defined]
        secure_server.ca_path = args.ca  # type: ignore[attr-defined]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(args.cert, args.key)
        secure_server.socket = context.wrap_socket(secure_server.socket, server_side=True)
        threading.Thread(target=secure_server.serve_forever, daemon=True).start()
        print(f"{APP_NAME} HTTPS listening on {args.host}:{args.https_port}", flush=True)
    print(f"{APP_NAME} listening on {args.host}:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
