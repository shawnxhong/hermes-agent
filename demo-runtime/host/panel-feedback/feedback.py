#!/usr/bin/python3
"""Run, inspect or replay the local Hermes-to-DigitalMan status mapping."""
import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import urllib.request

import yaml
from rules import changes, evaluate, load, replay

HERE = Path(__file__).resolve().parent
PROD = HERE.parent
CONFIG = PROD / "config/panel-feedback.yaml"
IPC = PROD / "ipc/panel-feedback"
LOCAL = Path.home() / ".local/state/hermes-panel-feedback"
PANEL = urllib.request.build_opener(urllib.request.ProxyHandler({}))
BOOT = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
ERRORS = (OSError, ValueError, KeyError, TypeError, yaml.YAMLError)
HEALTH_ERRORS = ERRORS + (subprocess.SubprocessError, RuntimeError)


def get(path):
    return json.loads(path.read_text())


def put(path, obj):
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False) + "\n")
    tmp.replace(path)


def api(path="state", agent=None):
    body = None if path == "state" else json.dumps({"agent": agent}).encode() if agent else b""
    req = urllib.request.Request("http://127.0.0.1:18765/ai/" + path, data=body, headers={"Content-Type": "application/json"})
    with PANEL.open(req, timeout=1) as response:
        value = json.load(response)
    if value.get("ok") is not True or type(value.get("loading")) != bool or not isinstance(value.get("working"), list):
        raise ValueError("Malformed panel response")
    return {"loading": value["loading"], "working": sorted(value["working"])}


def voice_facts():
    try:
        frame = get(IPC / "voice.json")
        if frame["boot"] == BOOT and 0 <= time.monotonic() - frame["monotonic"] < 4:
            return frame
    except ERRORS:
        pass
    return None


def production_ready():
    # Startup probes may connect to the exclusive wake subscription. A periodic
    # observer must not occupy that listener's backlog while the CLI owns it.
    if str(PROD) not in sys.path:
        sys.path.insert(0, str(PROD))
    import candidate_ctl as candidate
    build = get(PROD / "candidate.json")
    items = candidate.project_containers(build["project"], running=True)
    if not candidate.services_ready(items, set(build["background_services"]) | {"cli"}):
        raise RuntimeError("A required production container is unavailable")
    for item in items:
        role = candidate.identity(item)["service"]
        if item["Image"] != build["images"].get(role, build["images"]["services"]):
            raise RuntimeError("Unexpected image for " + role)
    for rel in ("ipc/asr/asr.sock", "ipc/tts/tts.sock", "ipc/wake/service.sock",
                "ipc/media/service.sock", "ipc/recording-quiet/service.sock", "state/mail-queue/service.sock"):
        if not (PROD / rel).is_socket():
            raise RuntimeError("Missing production socket: " + rel)
    with PANEL.open("http://127.0.0.1:8000/v3/models", timeout=1) as response:
        if not json.load(response).get("data"):
            raise RuntimeError("Model is not ready")
    return True


def button_control_ready():
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(0.5)
        client.connect(str(PROD / "state/run/voice-scenes.sock"))
        client.sendall(b'{"action":"status"}\n')
        return json.loads(client.makefile("rb").readline(16384)).get("ok") is True


def manual_remaining():
    try:
        value = get(LOCAL / "manual.json")
        return max(0, value["until"] - time.monotonic()) if value["boot"] == BOOT else 0
    except ERRORS:
        return 0


def append_record(name, fields):
    path = LOCAL / (name + ".jsonl")
    if path.exists() and path.stat().st_size >= 2_000_000:
        path.replace(LOCAL / ("previous-" + name + ".jsonl"))
    with path.open("a") as stream:
        timestamp = datetime.datetime.now().isoformat(timespec="milliseconds")
        stream.write(json.dumps(dict(time=timestamp, **fields)) + "\n")


def daemon(args):
    with (LOCAL / "reporter.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report_loop(args)


def report_loop(args):
    rows = load(args.config)
    reload_requested = False
    def request_reload(*_):
        nonlocal reload_requested
        reload_requested = True
    signal.signal(signal.SIGHUP, request_reload)
    previous = current = last_status = None
    last_stamp = None
    next_sync = next_health = 0
    healthy = False
    health_error = instance = button_ready = None
    failures = 0
    error = config_error = None
    held = False
    last_write = 0
    while True:
        now = time.monotonic()
        try:
            st = args.config.stat()
            stamp = (st.st_ino, st.st_mtime_ns)
            if reload_requested or stamp != last_stamp:
                last_stamp, reload_requested = stamp, False
                rows = load(args.config)
                config_error = None
        except ERRORS as exc:
            config_error = str(exc)
        frame = voice_facts()
        current_instance = frame["instance"] if frame else None
        if current_instance != instance:
            instance, healthy, failures, next_health = current_instance, False, 0, 0
            health_error = button_ready = None
        if frame and now >= next_health:
            next_health = now + 3
            try:
                if not production_ready():
                    raise RuntimeError("Production service is not ready")
                healthy, failures, health_error = True, 0, None
            except HEALTH_ERRORS as exc:
                failures += 1
                health_error = str(exc)
                if failures >= 2:
                    healthy = False
            try:
                button_ready = button_control_ready()
            except HEALTH_ERRORS:
                button_ready = False
        facts = {"service": "ready" if healthy else "starting" if frame else "unavailable",
                 "turns": frame["turns"] if frame else []}
        desired, matches = evaluate(rows, facts)
        source = {k: frame[k] for k in ("instance", "seq")} if frame else None
        if facts != previous:
            append_record("events", dict(source=source, **facts))
            previous = facts
        # A manual lease is visible across daemon restarts and expires automatically.
        with (LOCAL / "output.lock").open("a") as output_lock:
            fcntl.flock(output_lock, fcntl.LOCK_EX)
            paused = manual_remaining() > 0
            if held and not paused:
                current = None
                next_sync = 0
            held = paused
            if not args.record_only and not paused:
                try:
                    if now >= next_sync:
                        current = api()
                        next_sync = now + 30
                    if current is not None:
                        for path, agent in changes(current, desired):
                            request = dict(source=source, facts=facts, target=desired, path=path, agent=agent)
                            try:
                                current = api(path, agent)
                            except ERRORS as exc:
                                append_record("panel-calls", dict(**request, error=str(exc)))
                                raise
                            append_record("panel-calls", dict(**request, response=current))
                        error = None
                except ERRORS as exc:
                    current = None
                    next_sync = now + 2
                    error = str(exc)
        status = dict(button_control_ready=button_ready, health_error=health_error, facts=facts, rules=matches, desired=desired, panel=current, manual=paused,
                      record_only=args.record_only, error=error, config_error=config_error,
                      instance=frame["instance"] if frame else None)
        if status != last_status or now - last_write >= 2:
            put(LOCAL / "status.json", dict(status, pid=os.getpid(), monotonic=now, boot=BOOT))
            last_status, last_write = status, now
        time.sleep(0.15)


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", type=Path, default=CONFIG)
    commands = p.add_subparsers(dest="cmd", required=True)
    commands.add_parser("daemon").add_argument("--record-only", action="store_true")
    for cmd in ("status", "validate", "reload", "resume"):
        commands.add_parser(cmd)
    replay_p = commands.add_parser("replay")
    replay_p.add_argument("file", type=Path)
    replay_p.add_argument("--dry-run", action="store_true", required=True)
    commands.add_parser("manual").add_argument("--seconds", type=int, default=90, choices=range(1,3601), metavar="1..3600")
    args = p.parse_args()
    if args.cmd in ("validate", "reload", "replay"):
        rows = load(args.config)
        if args.cmd == "replay":
            for row in replay(rows, args.file):
                print(json.dumps(row, ensure_ascii=False))
            return
        if args.cmd == "validate":
            print("PASS", args.config)
            return
        if args.config != CONFIG:
            p.error("reload uses the installed active config")
        subprocess.run(["systemctl","--user","kill","--kill-whom=main","--signal=HUP",get(PROD / "candidate.json")["project"] + "-panel-feedback.service"],check=True)
        return
    LOCAL.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.cmd == "daemon":
        daemon(args)
    elif args.cmd == "status":
        data = get(LOCAL / "status.json")
        data["reporter_fresh"] = data["boot"] == BOOT and 0 <= time.monotonic()-data["monotonic"] < 6
        try:
            data["panel_live"] = api()
        except ERRORS as exc:
            data["panel_read_error"] = str(exc)
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        with (LOCAL / "output.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            seconds = args.seconds if args.cmd == "manual" else 0
            put(LOCAL / "manual.json", dict(boot=BOOT, until=time.monotonic()+seconds))
        print(f"Manual observation: {seconds} seconds")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, yaml.YAMLError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
