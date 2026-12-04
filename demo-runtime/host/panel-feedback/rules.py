"""Validate the editable policy and calculate one desired DigitalMan state."""
import json
from pathlib import Path

import yaml

SCENES = {"healthcare", "shopping", "travel", "home"}
SERVICES = {"ready", "starting", "unavailable"}
PHASES = {"recording", "transcribing", "queued", "agent_running", "tool_running", "reply_pending", "reply_playing"}


def choices(value, allowed, name):
    if not isinstance(value, list) or not value or any(not isinstance(x, str) or x not in allowed for x in value):
        raise ValueError(f"{name} requires a nonempty list from {sorted(allowed)}")


def load(path):
    cfg = yaml.safe_load(Path(path).read_text())
    if not isinstance(cfg, dict) or set(cfg) != {"version", "rules"} or type(cfg["version"]) != int or cfg["version"] not in (1, 2):
        raise ValueError("Expected version 1 or 2 and rules")
    rows = cfg["rules"]
    if not isinstance(rows, list) or not rows or rows[-1] != {"otherwise": "ready"}:
        raise ValueError("Last rule must be otherwise: ready")
    if cfg["version"] == 2 and rows[0] != {"when": {"service": ["starting", "unavailable"]}, "panel": "loading"}:
        raise ValueError("First rule must map starting and unavailable to loading")
    for i, row in enumerate(rows[:-1], 1):
        if not isinstance(row, dict):
            raise ValueError(f"Invalid rule {i}")
        action = row.get("panel")
        keys = {"when", "panel", "agent"} if action == "working" else {"when", "panel"}
        cond = row.get("when")
        if set(row) != keys or action not in ("loading", "ready", "working") or not isinstance(cond, dict):
            raise ValueError(f"Invalid fields in rule {i}")
        if action == "loading" and (set(cond) != {"service"} or "ready" in (cond.get("service") or [])):
            raise ValueError("Only startup or service loss may disable the panel buttons")
        if set(cond) == {"service"} and action != "working":
            choices(cond["service"], SERVICES, f"rule {i} service")
        elif cfg["version"] == 2 and set(cond) == {"turn_has_any"}:
            choices(cond["turn_has_any"], PHASES, f"rule {i} turn_has_any")
            if action == "working" and row["agent"] not in SCENES:
                raise ValueError(f"rule {i} requires a fixed panel button")
        elif cfg["version"] == 1 and set(cond) == {"turn_has_any", "scene"}:
            choices(cond["turn_has_any"], PHASES, f"rule {i} turn_has_any")
            choices(cond["scene"], SCENES, f"rule {i} scene")
            if action == "working" and row["agent"] != "turn_scene":
                raise ValueError(f"rule {i} agent must be turn_scene")
        else:
            raise ValueError(f"Invalid condition in rule {i}")
    return rows


def evaluate(rows, facts):
    service = facts["service"]
    if service not in SERVICES:
        raise ValueError("Invalid service fact")
    working = set()
    matched = []
    # First matching rule per turn; a global loading result clears the visible working set.
    for turn in facts["turns"] or [{}]:
        scene = turn.get("scene")
        phases = set(turn.get("phases", ()))
        for i, row in enumerate(rows, 1):
            condition = row.get("when", {})
            if "service" in condition and service not in condition["service"]:
                continue
            if "turn_has_any" in condition and not phases.intersection(condition["turn_has_any"]):
                continue
            if "scene" in condition and scene not in condition["scene"]:
                continue
            action = row.get("panel", row.get("otherwise"))
            matched.append(dict(rule=i, turn=turn.get("id"), scene=scene, panel=action))
            if action == "loading":
                return {"loading": True, "working": []}, matched
            if action == "working":
                working.add(scene if row["agent"] == "turn_scene" else row["agent"])
            break
    return {"loading": False, "working": sorted(working)}, matched


def changes(current, target):
    old = set(current["working"])
    new = set(target["working"])
    if target["loading"]:
        return [("service/loading-start", None)] if not current["loading"] or old else []
    ops = [] if not current["loading"] else [("service/loading-finished", None)]
    ops.extend(("task/start", agent) for agent in sorted(new-old))
    ops.extend(("task/finish", agent) for agent in sorted(old-new))
    return ops


def replay(rows, path):
    previous = {"loading": True, "working": []}
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip():
            continue
        record = json.loads(line)
        desired, matches = evaluate(rows, record)
        yield dict(line=n, time=record.get("time"), matches=matches, desired=desired, calls=changes(previous, desired))
        previous = desired
