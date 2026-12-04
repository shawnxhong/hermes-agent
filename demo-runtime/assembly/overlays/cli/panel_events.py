"""Voice process facts shared with the host; audio and transcripts never enter IPC."""
import json
import logging
import os
from pathlib import Path
from queue import Queue
from dataclasses import dataclass
import threading
import time
import uuid

_state = None


class Facts:
    def __init__(self, cli, directory):
        self.cli = cli
        self.directory = directory
        self.instance = uuid.uuid4().hex
        self.turns = {}
        self.lock = threading.RLock()
        self.signal = threading.Event()
        self.seq = 0

    def begin(self, phase, key=None):
        key = key or uuid.uuid4().hex
        with self.lock:
            self.turns[key] = {"phases": {phase}}
            self.signal.set()
        return key

    def change(self, key, remove=(), add=()):
        with self.lock:
            row = self.turns.get(key)
            if row is None:
                return
            row["phases"].difference_update(remove)
            row["phases"].update(add)
            if not row["phases"]:
                self.turns.pop(key)
            self.signal.set()

    def publish(self):
        with self.lock:
            turns = []
            for key, row in self.turns.items():
                phases = set(row["phases"])
                if phases == {"recording"} and not getattr(self.cli, "_voice_recording", False):
                    continue
                turns.append(dict(id=key, phases=sorted(phases)))
            self.seq += 1
            data = dict(instance=self.instance, seq=self.seq, boot=BOOT, monotonic=time.monotonic(), turns=turns)
        tmp = self.directory / (self.instance + ".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(self.directory / "voice.json")

    def run(self):
        last_warning = -60
        while True:
            self.signal.clear()
            try:
                self.publish()
            except OSError as exc:
                if time.monotonic() - last_warning >= 60:
                    logging.getLogger(__name__).warning("Panel snapshot: %s", exc)
                    last_warning = time.monotonic()
            self.signal.wait(1)


BOOT = Path("/proc/sys/kernel/random/boot_id").read_text().strip() if os.name == "posix" and Path("/proc/sys/kernel/random/boot_id").exists() else ""


def start(cli):
    global _state
    directory = os.environ.get("HERMES_PANEL_FEEDBACK_DIR")
    if not directory or _state is not None or os.environ.get("HERMES_CLI_VOICE_AUTO_START") != "1":
        return
    _state = Facts(cli, Path(directory))
    threading.Thread(target=_state.run, name="panel-feedback", daemon=True).start()


def begin(phase, key=None):
    return _state.begin(phase, key) if _state else None


def change(key, remove=(), add=()):
    if _state:
        _state.change(key, remove, add)


@dataclass
class QueuedInput:
    value: object
    turn: str


class InputQueue(Queue):
    """Keep a submitted turn active until the consumer accepts or discards it."""

    def put_turn(self, value, key=None):
        turn = begin("queued", key)
        self.put(QueuedInput(value, turn) if turn else value)

    def get_turn(self, timeout):
        item = super().get(timeout=timeout)
        if isinstance(item, QueuedInput):
            return item.value, item.turn
        return item, None

    def get(self, block=True, timeout=None):
        # Scene switches drain the queue through get_nowait().
        item = super().get(block, timeout)
        if isinstance(item, QueuedInput):
            change(item.turn, ("queued",))
            return item.value
        return item


def audio_start(key):
    change(key, ("agent_running",), ("reply_pending",))


def playing(key):
    if _state and key:
        with _state.lock:
            if "reply_pending" in _state.turns.get(key, {}).get("phases", ()):
                _state.change(key, ("reply_pending",), ("reply_playing",))


def audio_done(key):
    change(key, ("reply_playing", "reply_pending"), ())


def run_audio(key, target, *args, **kwargs):
    try:
        return target(*args, **kwargs)
    finally:
        audio_done(key)
