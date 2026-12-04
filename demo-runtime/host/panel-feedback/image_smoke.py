"""Exercise the derived CLI's actual TTS worker boundary without microphones or models."""
import json
import pathlib
import tempfile
import threading
import time
from unittest.mock import Mock, patch
import cli
from hermes_cli import panel_events as events
from tools import tts_tool

def wait_for(check):
    until=time.monotonic()+4
    while time.monotonic()<until:
        if check():
            return
        time.sleep(0.01)
    raise AssertionError("state change timed out")


with tempfile.TemporaryDirectory() as root:
    root=pathlib.Path(root)
    voice=object.__new__(cli.HermesCLI)
    voice._voice_tts=True
    voice._voice_continuous=False
    voice._voice_tts_done=threading.Event()
    voice._scene_controller=Mock()
    voice._scene_controller.status.return_value=dict(scene="travel",generation=3,switching=False)
    events._state=events.Facts(voice, root)
    key=voice._panel_turn=events.begin("agent_running")
    audio=root/"reply.wav"
    audio.write_bytes(b"test fixture")
    gates=[threading.Event() for _ in range(2)]
    def synth(**kwargs):
        assert gates[0].wait(3)
        return json.dumps({"success":True,"file_path":str(audio)})
    def play(path):
        assert events._state.turns[key]["phases"]=={"reply_playing"}
        assert gates[1].wait(3)
        return True
    with patch("tools.tts_tool.text_to_speech_tool",side_effect=synth),patch("tools.voice_mode.play_audio_file",side_effect=play),patch("hermes_cli.voice_wake_buffer.begin",return_value=None):
        voice._voice_speak_response_async("Test answer.")
        assert events._state.turns[key]["phases"]=={"reply_pending"}
        gates[0].set()
        wait_for(lambda: events._state.turns[key]["phases"]=={"reply_playing"})
        gates[1].set()
        wait_for(lambda: key not in events._state.turns)
    import queue
    from tools.tts_tool import ImmediateTTSUtterance
    q=queue.Queue()
    q.put(ImmediateTTSUtterance("Test sentence."))
    q.put(None)
    key=events.begin("agent_running")
    events.audio_start(key)
    audio.write_bytes(b"fixture")
    stages=[]
    with patch("tools.tts_streaming.resolve_streaming_provider",return_value=None),patch.object(tts_tool._SyncSentencePipeline,"_synthesize_to_tmp",return_value=str(audio)),patch("tools.voice_mode.play_audio_file",side_effect=lambda path: stages.append(set(events._state.turns[key]["phases"])) or True):
        events.run_audio(key,tts_tool.stream_tts_to_speaker,q,threading.Event(),threading.Event(),panel_turn=key)
    assert stages==[{"reply_playing"}] and key not in events._state.turns, stages
    print("PASS real batch TTS + streamed sentence worker; pending -> playing -> finished")

    # Exercise the same toggle request the four panel buttons send. Replace the
    # physical audio output and IPC bridge with stoppable test devices.
    from contextlib import ExitStack
    from hermes_cli.voice_scenes import DEFAULT_SCENES, SceneController
    for button in ("healthcare", "shopping", "travel", "home"):
        for mode in ("batch", "stream"):
            voice._scene_switching = False
            voice._voice_tts_stop = stop = threading.Event()
            voice._clear_active_overlays_for_interrupt = Mock()
            voice.session_id = "panel-interrupt-test"
            device_stopped = threading.Event()
            played = []
            def block_audio(path):
                played.append(path)
                if not device_stopped.wait(4):
                    raise AssertionError("Scene toggle did not stop output")
                return False

            controller = SceneController(voice, DEFAULT_SCENES, {}, play=Mock())
            controller._ack = Mock()
            key = voice._panel_turn = events.begin("agent_running")
            first, second = root/"first.wav", root/"second.wav"
            for path in (first, second):
                path.write_bytes(b"test audio")
            with ExitStack() as patches:
                for target, replacement in (
                        ("tools.voice_mode.play_audio_file", block_audio),
                        ("tools.voice_mode.stop_playback", device_stopped.set),
                        ("tools.voice_mode.stop_thinking_sound", Mock()),
                        ("tools.recording_quiet.end", Mock()),
                        ("tools.playback_control.request", Mock(return_value={"success": True})),
                        ("agent.skill_commands.build_preloaded_skills_prompt", Mock(return_value=("test", ["test"], []))),
                        ("hermes_cli.voice_outbox.cancel_session", Mock()),
                        ("hermes_cli.voice_wake_buffer.begin", Mock(return_value=None))):
                    patches.enter_context(patch(target, replacement))
                if mode == "batch":
                    patches.enter_context(patch.object(tts_tool, "text_to_speech_tool",
                        return_value=json.dumps({"success": True, "file_paths": list(map(str, (first, second)))})))
                    voice._voice_speak_response_async("Test two segments.")
                else:
                    patches.enter_context(patch("tools.tts_streaming.resolve_streaming_provider", return_value=None))
                    patches.enter_context(patch.object(tts_tool._SyncSentencePipeline, "_synthesize_to_tmp",
                                                       side_effect=map(str, (first, second))))
                    q = queue.Queue()
                    for word in ("First.", "Second."):
                        q.put(ImmediateTTSUtterance(word))
                    q.put(None)
                    events.audio_start(key)
                    worker = threading.Thread(target=events.run_audio, args=(key, tts_tool.stream_tts_to_speaker,
                                              q, stop, threading.Event()), kwargs={"panel_turn": key})
                    worker.start()
                wait_for(lambda: played and events._state.turns[key]["phases"] == {"reply_playing"})
                result = controller.request(button, action="toggle", request_id=f"{mode}-{button}")
                assert result["pending"] == button and result["switching"]
                wait_for(lambda: key not in events._state.turns)
                if mode == "stream":
                    worker.join(2)
                    assert not worker.is_alive()
                controller.media_thread.join(2)
                controller.mic_thread.join(2)
                assert device_stopped.is_set() and len(played) == 1, (mode, button, played)
    print("PASS four panel toggle requests during batch and streamed TTS; second segment suppressed")
