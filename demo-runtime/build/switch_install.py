#!/usr/bin/env python3
"""Switch a stopped desktop installation to a prepared source build and back."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from deploy import install_commands

DATA = ('state', 'gateway-state', 'work')
ALIASES = {'hermes': 'hermes', 'hermes-mode': 'mode', 'hermes-docker': 'raw'}


def stopped(runtime):
    config = json.loads((runtime / 'control.json').read_text())
    compose = ['docker', 'compose', '--env-file', config['env_file'], '-f', config['compose_file']]
    project = json.loads(subprocess.check_output(compose + ['config', '--format', 'json']))['name']
    running = subprocess.check_output(['docker', 'ps', '-q', '--filter', 'label=com.docker.compose.project=' + project])
    if running.strip():
        raise ValueError('Stop the existing services and finish active work for ' + project)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def owned(path, old):
    if not path.is_file():
        return False
    text = path.read_text()
    return any(str(f) in text for f in (old/'runtime_entry.py', old/'control.json',
                                         old.parent/'panel-feedback/feedback.py'))


def switch(old, new, undo, bindir):
    if old == new or not (new/'install-provenance.json').is_file():
        raise ValueError('Supply separate old and prepared new runtime directories')
    stopped(old)
    stopped(new)
    backup = new/'upgrade'
    backup.mkdir(mode=0o700, exist_ok=True)
    record = backup/'selectors.json'
    with (backup/'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not record.exists():
            if undo or (new/'switch.json').exists():
                raise ValueError('First switch requires a freshly prepared runtime')
            specs = {}
            extra = [(name, kind) for name, kind in ALIASES.items()
                     if owned(bindir/name, old)]
            install_commands(new, backup/'commands', extra)
            for cmd in (backup/'commands').iterdir():
                dest = bindir/cmd.name
                present = dest.exists() or dest.is_symlink()
                if present and not owned(dest, old):
                    raise ValueError('Command belongs to another installation: ' + str(dest))
                specs[cmd.name] = digest(dest) if present else None
            for name in DATA:
                if not (old/name).is_dir() or (new/name).is_symlink() or not (new/name).is_dir():
                    raise ValueError('Unexpected data directory: ' + name)
            temp = record.with_suffix('.tmp')
            temp.write_text(json.dumps(dict(old=str(old), commands=specs)))
            temp.replace(record)
        info = json.loads(record.read_text())
        if info['old'] != str(old):
            raise ValueError('Old runtime differs from the recorded switch')
        bindir.mkdir(parents=True, exist_ok=True)
        for name, original in info['commands'].items():
            cmd, dest, saved = backup/'commands'/name, bindir/name, backup/('old-'+name)
            selected = dest.is_symlink() and dest.readlink() == cmd
            if saved.exists() and digest(saved) != original:
                raise ValueError('Saved command changed: ' + name)
            if dest.exists() and not selected and digest(dest) != original:
                raise ValueError('Installed command changed: ' + name)
            if dest.is_symlink() and not dest.exists():
                raise ValueError('Broken selector: ' + str(dest))
            if undo:
                if selected:
                    dest.unlink()
                if saved.exists():
                    saved.replace(dest)
            elif not selected:
                if dest.exists():
                    dest.replace(saved)
                dest.symlink_to(cmd)
        for name in DATA:
            dest, saved, target = new/name, backup/('fresh-'+name), (old/name).resolve(strict=True)
            if dest.is_symlink() and dest.readlink() != target:
                raise ValueError('Unexpected data link: ' + str(dest))
            if undo:
                if dest.is_symlink():
                    dest.unlink()
                if saved.is_dir():
                    saved.replace(dest)
            elif not dest.is_symlink():
                if not saved.exists():
                    dest.replace(saved)
                dest.symlink_to(target, target_is_directory=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['select', 'restore'])
    parser.add_argument('--old', type=Path, required=True)
    parser.add_argument('--new', type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        switch(args.old.resolve(), args.new.resolve(), args.action == 'restore', Path.home()/'.local/bin')
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
