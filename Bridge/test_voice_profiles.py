"""Exercise build policy independently of the profile selected in this checkout."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from jarvis_voice_bridge import load_voice


class VoiceProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "voice"
        shutil.copytree(Path(__file__).resolve().parents[1] / "Shared/voice", self.root)

    def policy(self, names):
        policy = {"profiles": {"household": names, "owner": ["ask_henry"], "guest": []},
                  "devices": {}}
        (self.root / "profiles.json").write_text(json.dumps(policy))

    def test_surfaces_share_model_and_select_separate_tools(self):
        self.policy(["family_calendar"])
        models = json.loads((self.root / "models.json").read_text())
        models["live"] = "test-live"
        (self.root / "models.json").write_text(json.dumps(models))
        for surface, expected in [("echo", "family_calendar"), ("website", "ask_henry")]:
            config = load_voice(surface, self.root, profile="household" if surface == "echo" else "owner")
            self.assertEqual(config["live"]["model"], "test-live")
            self.assertEqual([t["name"] for t in config["responses"]["tools"]], [expected])
        self.assertNotIn("ask_henry", json.dumps(load_voice("echo", self.root, profile="household")["responses"]))

    def test_shared_prompt_and_catalog_follow_profile_only(self):
        self.policy(["family_calendar"])
        catalog = {"family_calendar": "Family fixture", "ask_henry": "Private agent fixture"}
        (self.root / "tools.json").write_text(json.dumps(catalog))
        for profile, allowed in (("household", ["family_calendar"]), ("owner", ["ask_henry"]), ("guest", [])):
            config = load_voice("echo", self.root, profile=profile, room="Study")
            self.assertEqual(config, load_voice("website", self.root, profile=profile, room="Study"))
            self.assertIn("Device room: Study", config["live"]["instructions"])
            self.assertEqual([t["description"] for t in config["responses"]["tools"]],
                             [catalog[name] for name in allowed])
            for name, description in catalog.items():
                self.assertEqual(description in config["live"]["instructions"], name in allowed)
                self.assertNotIn(name, config["responses"]["instructions"])
                if name not in allowed:
                    self.assertNotIn(name, json.dumps(config))

    def test_query_contract_and_guidance_follow_the_permission(self):
        self.policy(["family_calendar"])
        voice = (self.root / "prompts/tools/family-live.md").read_text().strip()
        guidance = (self.root / "prompts/tools/family.md").read_text().strip()
        for surface in ("website", "echo"):
            config = load_voice(surface, self.root, profile="household")
            self.assertIn(voice, config["live"]["instructions"])
            live = config["live"]["instructions"]
            self.assertNotIn("SpawnThinking", live)
            self.assertNotIn("{{capabilities}}", live)
            self.assertNotIn("ask_henry", live)
            self.assertIn("Backend tools:", live)
            self.assertEqual(live.count("- family_calendar:"), 1)
            self.assertNotIn(guidance, config["live"]["instructions"])
            self.assertIn(guidance, config["responses"]["instructions"])
            query = config["responses"]["tools"][-1]
            self.assertEqual(query["name"], "family_calendar")
            self.assertTrue(query["strict"])
            self.assertFalse(query["parameters"]["additionalProperties"])
            self.assertEqual(set(query["parameters"]["required"]),
                             {"start", "end", "view", "title", "after", "before", "ref"})
            other = load_voice(surface, self.root, profile="guest")
            self.assertNotIn(voice, other["live"]["instructions"])
            self.assertNotIn(guidance, other["responses"]["instructions"])
            self.assertNotIn("family_calendar", json.dumps(other))

    def test_invalid_allowlists_fail_closed(self):
        for names in [["ask_henry"], ["unknown"], ["ask_henry", "ask_henry"]]:
            with self.subTest(names=names), self.assertRaises(ValueError):
                self.policy(names)
                load_voice("echo", self.root)
