"""The ask_henry HTTP seam, exercised against an isolated SQLite ledger."""

import io
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import jarvis_voice_bridge as bridge


def make_ledger(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE jobs (
            id TEXT PRIMARY KEY, latest TEXT, status TEXT, reply TEXT, created REAL,
            relay_id TEXT, session_id TEXT, delegation_id TEXT, transcript TEXT,
            read_only INTEGER, updated REAL, device_id TEXT, delivery TEXT DEFAULT 'pending'
        )""")
        bridge.light_commands.schema(db)


class HenryAdmissionTests(unittest.TestCase):
    def test_staging_bridge_uses_only_staging_jobs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            live = root / 'Echo/delegations.sqlite3'
            staging = root / 'Staging/Echo/delegations.sqlite3'
            with patch.object(bridge.light_commands, 'DB', live):
                for env, expected in [('live', live), ('staging', staging)]:
                    access = bridge.Access(root / 'access', env)
                    state = bridge.BridgeState('fixture', root / 'audit.jsonl', access)
                    self.assertEqual(state.ledger, expected)

    def test_admit_once_poll_verified_result_and_ack(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = root / "ledger.sqlite3"
            make_ledger(ledger)
            state = bridge.BridgeState("test-token", root / "audit.jsonl")
            state.access.policy["profiles"]["owner"] = ["ask_henry"]
            state.access.policy["devices"]["test-browser"] = dict(name="Test", interface="browser",
                environment="live", room="Office", profile="owner")
            token = state.access.issue("test-browser")
            handler = object.__new__(bridge.Handler)
            handler.server = type("Server", (), {"state": state})()
            replies = []
            handler._json = lambda status, payload: replies.append((status, payload))

            def post(path, body):
                encoded = json.dumps(body).encode()
                handler.path = path
                handler.headers = {"Host": "localhost", "Authorization": "Bearer " + token,
                                   "Content-Length": str(len(encoded))}
                handler.rfile = io.BytesIO(encoded)
                handler.do_POST()
                return replies[-1]

            request = {"client_id": "test-browser", "voice_session_id": "session-1",
                       "delegation_id": "delegation-1", "response_id": "response-1",
                       "call_id": "call-1", "async_result": True,
                       "latest": "What's the weather tomorrow?",
                       "transcript": "You: What's the weather tomorrow?"}
            with patch.object(bridge.light_commands, "DB", ledger):
                first_status, first = post("/delegate", request)
                second_status, second = post("/delegate", request)
                self.assertEqual((first_status, second_status), (202, 202))
                self.assertEqual(first["request_id"], second["request_id"])
                self.assertEqual(first["route"], "voice_worker")
                with sqlite3.connect(ledger) as db:
                    row = db.execute("SELECT COUNT(*), MAX(read_only), MAX(status) FROM jobs").fetchone()
                    self.assertEqual(row, (1, 1, "queued"))
                    for column in ('progress_at REAL', 'progress_done INTEGER', 'progress_total INTEGER'):
                        db.execute('ALTER TABLE jobs ADD COLUMN ' + column)
                    db.execute("UPDATE jobs SET status='waiting', progress_done=3, progress_total=10, progress_at=?",
                               (time.time(),))

                handler.path = ("/api/results?client_id=test-browser&request_id="
                                + first["request_id"])
                handler.headers = {"Authorization": "Bearer " + token}
                handler.do_GET()
                pending = replies[-1][1]
                self.assertTrue(pending['pending'])
                self.assertEqual(pending['result']['progress'], {'done': 3, 'total': 10})
                self.assertNotIn('transcript', pending['result'])
                self.assertIsNone(bridge.voice_jobs.lookup(ledger, first['request_id'], 'web:other'))
                with sqlite3.connect(ledger) as db:
                    db.execute("UPDATE jobs SET status='completed', reply='Fixture answer.'")
                handler.do_GET()
                result_status, result = replies[-1]
                self.assertNotIn('progress', result['result'])
                self.assertEqual(result_status, 200)
                self.assertFalse(result["pending"])
                self.assertEqual(result["reply"], "Fixture answer.")
                self.assertEqual([result[key] for key in
                                  ("delegation_id", "response_id", "call_id")],
                                 ["delegation-1", "response-1", "call-1"])

                ack_status, _ack = post("/api/results/ack", {
                    "client_id": "test-browser", "request_ids": [first["request_id"]]})
                self.assertEqual(ack_status, 200)
                self.assertNotIn(first["request_id"], state.result_metadata("live-owner-test-browser"))
                with sqlite3.connect(ledger) as db:
                    self.assertEqual(db.execute("SELECT delivery FROM jobs").fetchone()[0],
                                     "accepted")


class HomeReceiptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.ledger = root / "ledger.sqlite3"
        make_ledger(self.ledger)
        ledger = patch.object(bridge.light_commands, "DB", self.ledger)
        ledger.start()
        self.addCleanup(ledger.stop)
        executor = patch.object(bridge, "run_fast_home_commands", return_value=("Verified.", 7))
        self.execute = executor.start()
        self.addCleanup(executor.stop)
        self.log = root / "audit.jsonl"
        self.state = bridge.BridgeState("fixture", self.log)
        access = self.state.access
        access.policy["profiles"]["owner"] = ["ask_henry"]
        self.tokens = {}
        for device in ("one", "two"):
            access.policy["devices"][device] = dict(name=device, interface="browser",
                environment="live", room="Office", profile="owner")
            self.tokens[device] = access.issue(device)
        self.body = dict(latest="Turn on the bathroom fan", delegation_id="fan-1",
                         async_result=True, client_id="browser", call_id="call-1")

    def request(self, path="/delegate", body=None, device="one", *, disconnect=False):
        handler = object.__new__(bridge.Handler)
        handler.server = type("Server", (), {"state": self.state})()
        replies = []
        if disconnect:
            handler.send_response = lambda status: replies.append((status, None))
            handler.send_header = lambda *_: None
            handler.end_headers = lambda: None
            handler.wfile = Mock()
            handler.wfile.write.side_effect = BrokenPipeError
        else:
            handler._json = lambda status, payload: replies.append((status, payload))
        handler.path = path
        handler.headers = {"Host": "localhost", "Authorization": "Bearer " + self.tokens[device]}
        if path.startswith("/api/results?"):
            handler.do_GET()
        else:
            encoded = json.dumps(self.body if body is None else body).encode()
            handler.headers["Content-Length"] = str(len(encoded))
            handler.rfile = io.BytesIO(encoded)
            handler.do_POST()
        self.assertEqual(len(replies), 1)
        return replies[0]

    def restart(self):
        self.state = bridge.BridgeState("fixture", self.log, self.state.access)

    def test_ack_and_restart_do_not_rearm_command(self):
        status, first = self.request()
        self.assertEqual((status, first["route"], first["reply"]), (200, "fast_home", "Verified."))
        identity = first["request_id"]
        retry = dict(self.body, client_id="different", voice_session_id="new", call_id="call-2")
        self.assertEqual(self.request(body=retry), (status, first))
        lookup = "/api/results?request_id=" + identity
        self.assertEqual(self.request(lookup, device="two")[0], 404)
        self.assertEqual(self.request(lookup)[1]["call_id"], "call-1")
        self.assertEqual(len(self.request("/api/results?client_id=ignored")[1]["results"]), 1)
        self.assertEqual(self.request("/api/results/ack", {"request_ids": [identity]})[0], 200)
        self.restart()
        self.assertEqual(self.request(body=retry), (status, first))
        self.assertNotIn("call_id", self.request(lookup)[1])
        self.assertEqual(self.request("/api/results?client_id=ignored")[1]["results"], [])
        self.execute.assert_called_once()
        other = self.request(device="two")[1]
        fresh = self.request(body=dict(self.body, delegation_id="fan-2"))[1]
        self.assertEqual(len({identity, other["request_id"], fresh["request_id"]}), 3)
        self.assertEqual(self.execute.call_count, 3)

    def test_lost_http_response_preserves_completed_receipt(self):
        self.assertEqual(self.request(disconnect=True)[0], 200)
        self.restart()
        status, result = self.request()
        self.assertEqual((status, result["result"]["status"], result["reply"]),
                         (200, "completed", "Verified."))
        self.execute.assert_called_once()

    def test_concurrent_retry_can_poll_without_executing_again(self):
        started, finish = threading.Event(), threading.Event()

        def wait_for_release(commands):
            started.set()
            if not finish.wait(5):
                raise TimeoutError()
            return "Verified.", 7

        self.execute.side_effect = wait_for_release
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.request)
            try:
                self.assertTrue(started.wait(3))
                status, retry = self.request()
                self.assertEqual(status, 202)
                self.assertTrue(retry["pending"])
                lookup = "/api/results?request_id=" + retry["request_id"]
                self.assertTrue(self.request(lookup)[1]["pending"])
                self.assertEqual(self.request("/api/results?client_id=x")[1]["results"], [])
            finally:
                finish.set()
            self.assertEqual(first.result()[1]["request_id"], retry["request_id"])
        self.assertEqual(self.request(lookup)[1]["reply"], "Verified.")
        self.execute.assert_called_once()

    def test_ambiguous_failure_is_terminal_even_after_restart(self):
        self.execute.side_effect = TimeoutError("private diagnostic")
        self.body["latest"] = "Turn on the bathroom lights and fan"
        first = self.request()
        self.assertEqual(first[1]["result"]["status"], "unverified")
        self.assertNotIn("private diagnostic", str(first))
        self.restart()
        self.assertEqual(self.request(), first)
        self.execute.assert_called_once()
        self.assertEqual(len(self.execute.call_args.args[0]), 2)

    def test_interrupted_claim_is_never_replayed_or_rerouted(self):
        # A follow-up stops parsing as a home command after context expires.
        self.state.contexts.set("live-owner-one", bridge.parse_home_command(self.body["latest"], None))
        self.body["latest"] = "Turn off those"
        self.execute.side_effect = SystemExit()
        with self.assertRaises(SystemExit):
            self.request()
        self.restart()
        retry = self.request()
        self.assertEqual(retry[1]["result"]["status"], "unverified")
        self.assertEqual(self.request("/api/results?client_id=x")[1]["results"][0]["status"], "unverified")
        self.execute.assert_called_once()
        with sqlite3.connect(self.ledger) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)

    def test_key_cannot_be_reused_for_another_route_or_action(self):
        self.request()
        for changed in ("Turn off the bathroom fan", "Turn on the kitchen lights", "What time is it?"):
            self.assertEqual(self.request(body=dict(self.body, latest=changed))[0], 409)
        with sqlite3.connect(self.ledger) as db:
            for table in ("jobs", "light_commands"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        for key, text in [("job", "What time is it?"), ("light", "Turn on the kitchen lights")]:
            self.assertEqual(self.request(body=dict(self.body, delegation_id=key, latest=text))[0], 202)
            self.assertEqual(self.request(body=dict(self.body, delegation_id=key))[0], 409)
        self.execute.assert_called_once()

    def test_legacy_result_stays_deliverable_without_reexecution(self):
        with sqlite3.connect(self.state.results_path) as db:
            db.execute("INSERT INTO results VALUES(?,?,?,?,?)",
                       ("legacy-id", "live-owner-one", "fan-1", "completed", "Saved."))
        self.restart()
        self.assertEqual(self.request()[0], 409)
        self.execute.assert_not_called()
        self.assertEqual(self.request("/api/results?client_id=x")[1]["results"][0]["request_id"],
                         "legacy-id")
        self.assertEqual(self.request("/api/results/ack", {"request_ids": ["legacy-id"]})[0], 200)
        self.assertEqual(self.request("/api/results?client_id=x")[1]["results"], [])

    def test_unkeyed_home_request_is_rejected_before_execution(self):
        for key in (None, "", "  ", "x" * 129, 12):
            self.assertEqual(self.request(body=dict(self.body, delegation_id=key))[0], 400)
        self.assertEqual(self.request(body={"latest": self.body["latest"]})[0], 400)
        self.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
