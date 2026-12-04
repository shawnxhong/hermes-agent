"""Release-specific regressions for policy, lifecycle and HTTP reconciliation."""
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import feedback
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "assembly/overlays/cli"))
import panel_events as events
from rules import changes, evaluate, load, replay

D = Path(__file__).parent
TRAVEL = "travel"


def row(key, scene, *phases):
    return dict(id=key, scene=scene, generation=1, phases=list(phases))


def facts(*turns, service="ready"):
    return dict(service=service, turns=list(turns))


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.tmp = Path(self.directory.name)
        self.rules = load(D / "profiles/default.yaml")
        self.cli = Mock()
        self.cli._scene_controller.status.return_value = {"switching": False, "generation": 1, "scene": TRAVEL}
        self.events = events.Facts(self.cli, self.tmp)

    def test_reference_count_independent_of_scene(self):
        for rows, expected in [
            ((row("1", TRAVEL, "agent_running"), row("2", TRAVEL, "reply_playing")), [TRAVEL]),
            ((row("2", TRAVEL, "reply_playing"),), [TRAVEL]),
            ((row("2", TRAVEL, "reply_playing"), row("3", "home", "agent_running")), [TRAVEL]),
            ((row("3", "home", "agent_running"),), [TRAVEL]),
            ((row("4", None, "agent_running"),), [TRAVEL]),
        ]:
            result, matches = evaluate(self.rules, facts(*rows))
            self.assertEqual(result["working"], expected)
        a = {"loading": False, "working": ["travel"]}
        self.assertEqual(changes(a, {"loading": True, "working": []}), [("service/loading-start", None)])
        self.assertEqual(changes({"loading": True, "working":[]}, a), [("service/loading-finished",None),("task/start","travel")])
        self.assertEqual(changes(a,a), [])

    def test_turn_outlives_async_speech(self):
        with patch.object(events, "_state", self.events):
            turn = events.begin("agent_running")
            events.playing(turn)  # pre-tool acknowledgement
            self.assertEqual(self.events.turns[turn]["phases"], {"agent_running"})
            events.audio_start(turn)
            events.change(turn, ("agent_running", "tool_running"))
            events.playing(turn)
            self.events.publish()
            snap = json.loads((self.tmp / "voice.json").read_text())
            self.assertEqual(snap["turns"], [dict(id=turn, phases=["reply_playing"])])
            self.cli._scene_controller.status.return_value.update(scene="home",generation=2)
            other = events.begin("agent_running")
            with self.assertRaises(OSError):
                events.run_audio(turn, lambda: (_ for _ in ()).throw(OSError("playback")))
            self.assertNotIn(turn, self.events.turns)
            self.cli._scene_controller.status.assert_not_called()
            events.audio_done(turn)
            self.assertIn(other, self.events.turns)

    def test_replay_triplet(self):
        path = D / "example.jsonl"
        starts, ends = [], []
        for name in ("default", "transcription", "agent-only"):
            records = list(replay(load(D / f"profiles/{name}.yaml"), path))
            starts.append([r["line"] for r in records if ("task/start", TRAVEL) in r["calls"]])
            ends.append([r["line"] for r in records if ("task/finish", TRAVEL) in r["calls"]])
        self.assertEqual(starts, [[3], [4], [5]])
        self.assertEqual(ends, [[9], [9], [7]])

    def test_invalid_policy(self):
        p = self.tmp / "policy"
        for s in ("unknown_phase", "other_agent"):
            text = (D / "profiles/default.yaml").read_text().replace("agent_running" if s=="unknown_phase" else "travel", s)
            p.write_text(text)
            with self.assertRaises(ValueError):
                load(p)

    def test_pending_turn_handoff_discard_and_interrupt(self):
        with patch.object(events, "_state", self.events):
            queue = events.InputQueue()
            capture = events.begin("transcribing")
            queue.put_turn("voice", capture)
            events.change(capture, ("transcribing",))
            self.assertEqual(self.events.turns[capture]["phases"], {"queued"})
            value, turn = queue.get_turn(0)
            self.assertEqual((value, turn), ("voice", capture))
            events.begin("agent_running", turn)
            events.audio_start(turn)
            events.playing(turn)
            queue.put_turn("keyboard")
            events.audio_done(turn)
            self.events.publish()
            live = json.loads((self.tmp / "voice.json").read_text())["turns"]
            self.assertEqual(evaluate(self.rules, facts(*live))[0], {"loading": False, "working": [TRAVEL]})
            self.assertEqual(queue.get_nowait(), "keyboard")
            self.assertFalse(self.events.turns)

    def test_active_phases_never_disable_buttons(self):
        from rules import PHASES
        for phase in PHASES:
            self.assertEqual(evaluate(self.rules, facts(row("test", None, phase)))[0],
                             {"loading":False, "working":[TRAVEL]})
        policy = (D/"profiles/default.yaml").read_text()
        for version in (policy.replace("panel: working", "panel: loading").replace("    agent: travel\n", ""),
                        policy.replace("service: [starting, unavailable]", "service: [ready]")):
            bad = self.tmp/"invalid.yaml"
            bad.write_text(version)
            with self.assertRaises(ValueError):
                load(bad)

    def test_stale_snapshots_and_manual_expiry(self):
        with patch.object(feedback, "IPC", self.tmp), patch.object(feedback,"LOCAL",self.tmp):
            self.events.publish()
            self.assertIsNotNone(feedback.voice_facts())
            with patch.object(feedback,"BOOT","older"):
                self.assertIsNone(feedback.voice_facts())
            feedback.put(self.tmp / "manual.json", {"until":feedback.time.monotonic()+10, "boot":feedback.BOOT})
            self.assertGreater(feedback.manual_remaining(),0)
            with patch.object(feedback.time,"monotonic",return_value=10**12):
                self.assertEqual(feedback.manual_remaining(),0)
                self.assertIsNone(feedback.voice_facts())

    def test_ready_does_not_open_a_worker_subscription(self):
        role = {"Id":"id","Image":"expected"}
        candidate = Mock()
        candidate.project_containers.return_value = [role]
        candidate.identity.return_value = {"service":"cli"}
        stack = SimpleNamespace(CONFIG={"images":{"cli":"expected","services":"other"}},PROJECT="demo",
                                ROLES=["aisp-wake"],SOCKETS=["ipc/wake/service.sock"],candidate=candidate)
        scene = Mock()
        from io import BytesIO
        scene.makefile.return_value.readline.return_value = b'{"ok":true}\n'
        with patch.dict("sys.modules", {"candidate_ctl":candidate}), patch.object(Path,"is_socket",return_value=True), patch.object(feedback,"PROD",self.tmp), patch.object(feedback.socket,"socket") as factory, patch.object(feedback.PANEL,"open") as http:
            http.return_value.__enter__.return_value = BytesIO(b'{"data":[{}]}')
            factory.return_value.__enter__.return_value = scene
            feedback.put(self.tmp/"candidate.json", dict(project=stack.PROJECT, images=stack.CONFIG["images"], background_services=stack.ROLES))
            self.assertTrue(feedback.production_ready())
            factory.assert_not_called()
            self.assertTrue(feedback.button_control_ready())
            scene.connect.assert_called_once_with(str(self.tmp/"state/run/voice-scenes.sock"))
            candidate.project_containers.assert_called_once_with("demo",running=True)

    def test_daemon_reloads_and_recovers_without_replaying_finished_tasks(self):
        cfg = self.tmp/"active.yaml"
        cfg.write_bytes((D/"profiles/default.yaml").read_bytes())
        clock = [100.]
        snapshot = {"instance": "voice1", "seq": 0, "turns": [row("r", TRAVEL, "transcribing")]}
        real_panel = {"loading": True, "working": []}
        calls, statuses = [], []
        fail_once = [False]

        def api(path="state", agent=None):
            if fail_once[0]:
                fail_once[0] = False
                raise TimeoutError("panel offline")
            if path != "state":
                calls.append((path, agent))
            if path == "service/loading-finished":
                real_panel["loading"] = False
            elif path == "service/loading-start":
                real_panel.update(loading=True, working=[])
            elif path == "task/start":
                real_panel["working"] = [agent]
            elif path == "task/finish":
                real_panel["working"] = []
            return dict(loading=real_panel["loading"], working=list(real_panel["working"]))

        def advance(_):
            statuses.append(feedback.get(self.tmp/"status.json"))
            tick = len(statuses)
            snapshot["seq"] += 1
            clock[0] += 3
            if tick == 1:
                cfg.write_bytes((D/"profiles/transcription.yaml").read_bytes())
            elif tick == 2:
                cfg.write_text("version: 0")
            elif tick == 3:
                feedback.put(self.tmp/"manual.json", {"boot":feedback.BOOT,"until":clock[0]+5})
                real_panel.update(loading=True,working=[])
            elif tick == 5:
                fail_once[0] = True
            elif tick == 7:
                snapshot["turns"] = []
            elif tick == 8:
                raise KeyboardInterrupt

        args = SimpleNamespace(config=cfg,record_only=False)
        with patch.object(feedback,"LOCAL",self.tmp), patch.object(feedback.signal,"signal"), patch.object(feedback,"voice_facts",return_value=snapshot), patch.object(feedback,"production_ready",return_value=True), patch.object(feedback,"button_control_ready",return_value=False), patch.object(feedback,"api",side_effect=api), patch.object(feedback.time,"monotonic",side_effect=lambda:clock[0]), patch.object(feedback.time,"sleep",side_effect=advance):
            with self.assertRaises(KeyboardInterrupt):
                feedback.daemon(args)
        self.assertEqual(calls, [("service/loading-finished",None), ("task/start",TRAVEL),
                                 ("service/loading-finished",None), ("task/start",TRAVEL), ("task/finish",TRAVEL)])
        self.assertFalse(statuses[1]["button_control_ready"])
        self.assertEqual(statuses[1]["desired"]["working"], [TRAVEL])
        self.assertTrue(statuses[2]["config_error"])
        self.assertTrue(statuses[3]["manual"])
        self.assertTrue(statuses[5]["error"])
        self.assertIsNone(statuses[6]["error"])
        self.assertEqual(statuses[-1]["panel"], {"loading":False,"working":[]})



if __name__ == "__main__":
    unittest.main()
