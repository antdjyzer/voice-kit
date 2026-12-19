import importlib.util
import io
import sys
import tempfile
import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch


MODULE_PATH = Path(__file__).with_name("jarvis_voice_bridge.py")
SPEC = importlib.util.spec_from_file_location("jarvis_voice_bridge", MODULE_PATH)
bridge = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = bridge
SPEC.loader.exec_module(bridge)


class HomeCommandTests(unittest.TestCase):
    def test_disabled_tools_are_rejected_before_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            state = bridge.BridgeState("secret", Path(directory) / "audit.jsonl")
            handler = object.__new__(bridge.Handler)
            handler.server = type("Server", (), {"state": state})()
            handler.headers = {"Host": "localhost", "Content-Length": "2",
                               "Authorization": "Bearer secret"}
            for path, tool in bridge.TOOL_ROUTES.items():
                handler.path = path
                handler.rfile = io.BytesIO(b"{}")
                replies = []
                handler._json = lambda status, payload: replies.append((status, payload))
                with patch.dict(state.access.policy["profiles"], household=[]):
                    handler.do_POST()
                self.assertEqual(replies, [(403, {"error": "Tool disabled"})])

    def test_explicit_office_command(self):
        command = bridge.parse_home_command("Turn on my office lights", None)
        self.assertEqual(command.entity_id, "light.office")
        self.assertEqual(command.action, "on")

    def test_contextual_brightness(self):
        previous = bridge.HomeCommand("on", "light.office", "office")
        command = bridge.parse_home_command("dim them to 50 percent", previous)
        self.assertEqual(command.entity_id, "light.office")
        self.assertEqual(command.brightness, 50)

    def test_context_is_required_for_pronoun(self):
        self.assertIsNone(bridge.parse_home_command("dim them to 50 percent", None))

    def test_sofa_switch_wins_over_living_room_group(self):
        command = bridge.parse_home_command("Turn off the sofa lights in the living room", None)
        self.assertEqual(command.entity_id, "switch.sample_sofa")
        self.assertEqual(command.action, "off")

    def test_room_command_does_not_require_word_lights(self):
        command = bridge.parse_home_command("Turn off the kitchen, maybe", None)
        self.assertEqual(command.entity_id, "light.kitchen")
        self.assertEqual(command.action, "off")

    def test_compound_bathroom_command_resolves_both_exact_entities(self):
        commands = bridge.parse_home_commands(
            "Turn off the lights and fan in the bathroom", None
        )
        self.assertEqual(
            [command.entity_id for command in commands],
            ["light.sample_bathroom", "switch.sample_fan"],
        )
        self.assertTrue(all(command.action == "off" for command in commands))

    def test_bathroom_fan_command_maps_to_exact_switch(self):
        command = bridge.parse_home_command("Turn off the bathroom fan", None)
        self.assertEqual(command.entity_id, "switch.sample_fan")
        self.assertEqual(command.device_name, "fan")

    def test_bathroom_light_uses_canonical_group(self):
        command = bridge.parse_home_command("Turn off the bathroom lights", None)
        self.assertEqual(command.entity_id, "light.sample_bathroom")

    def test_unknown_fan_does_not_enter_fast_lane(self):
        self.assertIsNone(bridge.parse_home_command("Turn off the kitchen fan", None))

    def test_compound_reply_requires_both_commands_to_verify(self):
        commands = bridge.parse_home_commands(
            "Turn off the lights and fan in the bathroom", None
        )
        original = bridge.run_fast_home
        calls = []
        try:
            bridge.run_fast_home = lambda command: (calls.append(command.entity_id) or ("ok", 1))
            reply, _duration = bridge.run_fast_home_commands(commands)
        finally:
            bridge.run_fast_home = original
        self.assertEqual(calls, ["light.sample_bathroom", "switch.sample_fan"])
        self.assertEqual(reply, "Your bathroom lights and fan are off.")

    def test_compound_status_reports_each_observed_state(self):
        commands = bridge.parse_home_commands(
            "What is the status of the bathroom lights and fan?", None
        )
        original = bridge.run_fast_home
        replies = iter([
            ("Your bathroom lights are off.", 1),
            ("Your bathroom fan is on.", 1),
        ])
        try:
            bridge.run_fast_home = lambda _command: next(replies)
            reply, _duration = bridge.run_fast_home_commands(commands)
        finally:
            bridge.run_fast_home = original
        self.assertEqual(
            reply,
            "Your bathroom lights are off. Your bathroom fan is on.",
        )

    def test_unrelated_request_goes_to_openclaw(self):
        self.assertIsNone(bridge.parse_home_command("What's the weather tomorrow?", None))

    def test_delegation_store_shares_sibling_work(self):
        store = bridge.DelegationStore()
        store.begin("client", "one", "delegation-one", "Check today's forecast")
        store.finish("client", "one", "completed", "Rain is likely.", 1200)
        store.begin("client", "two", "delegation-two", "What about tomorrow?")
        context = store.shared_context("client", "two")
        self.assertIn("Check today's forecast", context)
        self.assertIn("Rain is likely.", context)
        self.assertNotIn("What about tomorrow?", context)

    def test_completed_callbacks_remain_until_acknowledged(self):
        store = bridge.DelegationStore()
        store.begin("client", "request", "delegation", "Check the weather")
        store.finish("client", "request", "completed", "It is dry.", 1000)
        self.assertEqual(store.pending_results("client")[0]["reply"], "It is dry.")
        store.acknowledge("client", ["request"])
        self.assertEqual(store.pending_results("client"), [])

    def test_read_only_lookups_are_parallel_safe(self):
        self.assertTrue(bridge.is_parallel_safe_request("What's the weather tomorrow?"))
        self.assertTrue(bridge.is_parallel_safe_request("Review my latest recipe notes"))
        self.assertTrue(bridge.is_parallel_safe_request("Check the weather in Paris"))

    def test_state_changes_are_not_parallel_safe(self):
        self.assertFalse(bridge.is_parallel_safe_request("Delete the grocery list"))
        self.assertFalse(bridge.is_parallel_safe_request("Send Example Contact a message"))
        self.assertFalse(bridge.is_parallel_safe_request("Turn off the office lights"))

    def test_web_pairing_code_is_one_time(self):
        with tempfile.TemporaryDirectory() as directory:
            original = bridge.PAIRING_PATH
            bridge.PAIRING_PATH = Path(directory) / "pairing.json"
            try:
                bridge.PAIRING_PATH.write_text(json.dumps({
                    "code": "correct-code",
                    "expires": time.time() + 30,
                }))
                state = bridge.BridgeState("secret-token", Path(directory) / "audit.jsonl")
                self.assertIsNone(state.exchange_pairing_code("wrong-code"))
                self.assertEqual(state.exchange_pairing_code("correct-code"), "secret-token")
                self.assertIsNone(state.exchange_pairing_code("correct-code"))
            finally:
                bridge.PAIRING_PATH = original

    def test_build_metadata_is_served_from_installed_web_assets(self):
        handler = object.__new__(bridge.Handler)
        handler.path = '/build.json'
        observed = []
        handler._serve_file = lambda path, content_type: observed.append((path, content_type))
        handler.do_GET()
        self.assertEqual([(bridge.WEB_ROOT / 'build.json', 'application/json')], observed)

    def test_live_session_preserves_sdp_line_endings(self):
        handler = object.__new__(bridge.Handler)
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"session":{"id":"live_test"},"transport":{"sdp":"answer"}}'

        original_keychain = bridge.keychain_password
        original_urlopen = bridge.urlopen
        try:
            bridge.keychain_password = lambda *_args: "test-key"

            def fake_urlopen(request, timeout):
                captured["payload"] = json.loads(request.data)
                return Response()

            bridge.urlopen = fake_urlopen
            state = type("State", (), {"audit": type("Audit", (), {"write": lambda *_args, **_kwargs: None})()})()
            handler.server = type("Server", (), {"state": state})()
            handler._json = lambda *_args, **_kwargs: None
            offer = "v=0\r\na=group:BUNDLE 0\r\n"
            handler._create_live_session({"sdp": offer}, bridge.VOICE_CONFIG)
            self.assertEqual(captured["payload"]["transport"]["sdp"], offer)
            self.assertEqual("delegation" in captured["payload"]["session"], bool(bridge.ALLOWED_TOOLS))
            self.assertEqual(captured["payload"]["session"]["instructions"],
                             bridge.VOICE_CONFIG["live"]["instructions"])
        finally:
            bridge.keychain_password = original_keychain
            bridge.urlopen = original_urlopen

    def test_responses_session_has_narrow_tools(self):
        handler = object.__new__(bridge.Handler)
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"transport":{"sdp":"answer"}}'

        with tempfile.TemporaryDirectory() as directory:
            state = bridge.BridgeState("token", Path(directory) / "audit.jsonl", prefetch_calendar=True)
            handler.server = type("Server", (), {"state": state})()
            handler._json = lambda status, result: captured.update(status=status, result=result)
            with patch.object(bridge, "keychain_password", return_value="test-key"), \
                 patch.object(bridge, "urlopen", side_effect=lambda request, timeout: (
                     captured.update(payload=json.loads(request.data)) or Response())):
                with patch.object(bridge.calendar_today, "prefetch") as warm:
                    handler._create_live_session({"sdp": "offer"}, bridge.VOICE_CONFIG)
                    warm.assert_called_once_with(bridge.ALLOWED_TOOLS)
        if not bridge.ALLOWED_TOOLS:
            self.assertNotIn("delegation", captured["payload"]["session"])
            return
        delegation = captured["payload"]["session"]["delegation"]
        self.assertEqual(delegation["type"], "responses")
        self.assertEqual({tool["name"] for tool in delegation["responses"]["tools"]},
                         bridge.ALLOWED_TOOLS)
        for tool in delegation["responses"]["tools"]:
            params = tool["parameters"]
            self.assertEqual(bool(params["properties"]), tool["name"] == "family_calendar")
            self.assertEqual(set(params["required"]), set(params["properties"]))
        self.assertEqual(delegation["responses"]["instructions"],
                         bridge.VOICE_CONFIG["responses"]["instructions"])
        self.assertTrue(all(isinstance(tool["description"], str)
                            for tool in delegation["responses"]["tools"]))
        self.assertEqual(captured["status"], 201)

    def test_reviewable_config_rejects_unknown_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            import shutil
            root = Path(directory) / "voice"
            shutil.copytree(Path(__file__).resolve().parents[1] / "Shared/voice", root)
            path = root / "tools.json"
            config = json.loads(path.read_text())
            config["unsupported_tool"] = {}
            path.write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, "implemented handlers"):
                bridge.load_voice("website", root)

    def test_calendar_endpoint_requires_auth_and_session(self):
        with tempfile.TemporaryDirectory() as directory:
            state = bridge.BridgeState("secret", Path(directory) / "audit.jsonl")
            state.access.policy["profiles"]["household"] = ["family_calendar"]
            handler = object.__new__(bridge.Handler)
            handler.server = type("Server", (), {"state": state})()
            replies = []
            handler._json = lambda status, payload: replies.append((status, payload))
            handler.path = "/api/calendar/query"
            handler.headers = {"Host": "localhost", "Content-Length": "2"}
            handler.rfile = io.BytesIO(b"{}")
            with patch.object(bridge.CalendarSession, "query") as read:
                handler.do_POST()
                self.assertEqual(replies[-1][0], 401)
                read.assert_not_called()
                handler.headers["Authorization"] = "Bearer secret"
                handler.headers["Origin"] = "https://elsewhere"
                handler.rfile = io.BytesIO(b"{}")
                handler.do_POST()
                self.assertEqual(replies[-1][0], 403)
                handler.headers["Origin"] = "https://localhost"
                handler.headers.update({
                    "X-Voice-Session-Id": "session-1",
                    "X-Voice-Delegation-Id": "delegation-1",
                    "X-Voice-Response-Id": "response-1",
                    "X-Voice-Call-Id": "call-1",
                })
                handler.rfile = io.BytesIO(b"{}")
                read.return_value = {"source": "family", "date": "2026-11-22",
                                     "events": [], "cache_hit": True, "elapsed_ms": 1.0}
                handler.do_POST()
                self.assertEqual(replies[-1][0], 200)
                self.assertEqual(replies[-1][1]["result"]["source"], "family")
                del handler.headers["X-Voice-Session-Id"]
                handler.rfile = io.BytesIO(b"{}")
                handler.do_POST()
                self.assertEqual(replies[-1][0], 400)
                read.assert_called_once()
            audit = [json.loads(line) for line in state.audit.path.read_text().splitlines()]
            self.assertEqual(audit[0]["route"], "family_calendar")
            self.assertEqual([audit[0][key] for key in ("delegation_id", "response_id", "call_id")],
                             ["delegation-1", "response-1", "call-1"])

    def test_trace_endpoint_accepts_only_authenticated_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            state = bridge.BridgeState("secret", Path(directory) / "audit.jsonl")
            handler = object.__new__(bridge.Handler)
            handler.server = type("Server", (), {"state": state})()
            handler.path = "/api/trace"
            record = {"event": "tool_selected", "client_id": "browser-1",
                      "voice_session_id": "session-1", "delegation_id": "delegation-1",
                      "response_id": "response-1", "call_id": "call-1",
                      "tool": "family_calendar"}
            replies = []
            handler._json = lambda status, payload: replies.append((status, payload))

            def submit(value, authenticated=True):
                data = json.dumps(value).encode()
                handler.headers = {"Host": "localhost", "Content-Length": str(len(data))}
                if authenticated:
                    handler.headers["Authorization"] = "Bearer secret"
                handler.rfile = io.BytesIO(data)
                handler.do_POST()
                return replies[-1][0]

            self.assertEqual(submit(record, authenticated=False), 401)
            self.assertEqual(submit({**record, "transcript": "private words"}), 400)
            self.assertEqual(submit({**record, "call_id": "bad\nprivate"}), 400)
            self.assertEqual(submit({**record, "event": ["tool_selected"]}), 400)
            self.assertFalse(state.audit.path.exists())
            self.assertEqual(submit(record), 200)
            saved = json.loads(state.audit.path.read_text().splitlines()[0])
            self.assertEqual(saved["route"], "voice_trace")
            self.assertEqual([saved[key] for key in ("delegation_id", "response_id", "call_id")],
                             ["delegation-1", "response-1", "call-1"])
            self.assertNotIn("transcript", saved)

    def test_tool_ids_survive_bridge_restart_and_are_client_scoped(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "audit.jsonl"
            state = bridge.BridgeState("secret", log)
            ids = {"delegation_id": "delegation-1", "response_id": "response-1",
                   "call_id": "call-1"}
            state.remember_tool("browser-1", "job-1", ids)
            state.remember_tool("browser-1", "job-1", {**ids, "call_id": "duplicate-call"})
            restarted = bridge.BridgeState("secret", log)
            self.assertEqual(restarted.result_metadata("browser-1")["job-1"], ids)
            self.assertEqual(restarted.result_metadata("other-browser"), {})

    def test_results_endpoint_returns_saved_call_ids_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            state = bridge.BridgeState("secret", Path(directory) / "audit.jsonl")
            ids = {"delegation_id": "delegation-1", "response_id": "response-1",
                   "call_id": "call-1"}
            state.remember_tool("live-owner-test-browser", "job-1", ids)
            restarted = bridge.BridgeState("secret", state.audit.path)
            handler = object.__new__(bridge.Handler)
            handler.server = type("Server", (), {"state": restarted})()
            restarted.access.policy["profiles"]["owner"] = ["ask_henry"]
            restarted.access.policy["devices"]["test-browser"] = dict(name="Test", interface="browser",
                environment="live", room="Office", profile="owner")
            handler.headers = {"Authorization": "Bearer " + restarted.access.issue("test-browser")}
            replies = []
            handler._json = lambda status, payload: replies.append((status, payload))
            light_db = Path(directory) / "lights.sqlite3"
            with bridge.closing(bridge.sqlite3.connect(light_db)) as db:
                db.execute("CREATE TABLE light_commands(id TEXT, status TEXT, reply TEXT, evidence TEXT, client TEXT)")
            handler.path = "/api/results?client_id=browser-1&request_id=job-1"
            with patch.object(bridge.light_commands, "DB", light_db), \
                 patch.object(bridge.voice_jobs, "lookup", return_value={
                     "id": "job-1", "status": "completed", "reply": "Verified result."}):
                handler.do_GET()
            self.assertEqual(replies[-1][0], 200)
            self.assertEqual([replies[-1][1][key] for key in ids], list(ids.values()))

    def test_calendar_failure_does_not_disclose_private_error(self):
        with tempfile.TemporaryDirectory() as directory:
            state = bridge.BridgeState("secret", Path(directory) / "audit.jsonl")
            state.access.policy["profiles"]["household"] = ["family_calendar"]
            handler = object.__new__(bridge.Handler)
            handler.server = type("Server", (), {"state": state})()
            handler.path = "/api/calendar/query"
            handler.headers = {"Host": "localhost", "Content-Length": "2",
                               "Authorization": "Bearer secret"}
            handler.rfile = io.BytesIO(b"{}")
            replies = []
            handler._json = lambda status, payload: replies.append((status, payload))
            handler.headers["X-Voice-Session-Id"] = "session-1"
            with patch.object(bridge.CalendarSession, "query", side_effect=RuntimeError("private value")):
                handler.do_POST()
            self.assertEqual(replies[-1][0], 503)
            self.assertNotIn("private value", json.dumps(replies[-1]))


if __name__ == "__main__":
    unittest.main()
