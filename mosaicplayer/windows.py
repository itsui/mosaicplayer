"""Several MosaicPlayer windows: open another one, and move videos between them.

Each window is its own process, so a second mosaic doesn't slow down the first.
A video moves as one line of JSON (its path, position, sound, speed and size),
on the new window's command line or as the data of a drag.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from PySide6.QtCore import QMimeData, QProcess, QProcessEnvironment

from .playlist import Entry
from .support import system_env

# Only MosaicPlayer accepts this. The file itself is deliberately not offered:
# a file manager would move or copy the video on a drop.
VIDEO_MIME = "application/x-mosaicplayer-video"


def entry_to_json(entry: Entry) -> str:
    # The other window may have been started from another folder: full paths only.
    path = entry.path if "://" in entry.path else os.path.abspath(entry.path)
    return json.dumps({"path": path, "params": entry.to_gpls_params()})


def entry_from_json(text: str) -> Entry | None:
    """The video described by ``text``; None if it isn't one or the file is gone."""
    try:
        data = json.loads(text)
        path, params = data["path"], data.get("params", {})
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(path, str) or not isinstance(params, dict):
        return None
    if "://" not in path and not os.path.isfile(path):
        return None
    return Entry.from_gpls_params(path, params)


def video_mime(entry: Entry) -> QMimeData:
    mime = QMimeData()
    mime.setData(VIDEO_MIME, entry_to_json(entry).encode())
    return mime


def entry_from_mime(mime: QMimeData) -> Entry | None:
    if not mime.hasFormat(VIDEO_MIME):
        return None
    return entry_from_json(bytes(mime.data(VIDEO_MIME)).decode(errors="replace"))


def new_window_command(entry: Entry | None = None) -> tuple[list[str], dict]:
    """(command, environment) that opens another window, with ``entry`` in it if given."""
    env = dict(os.environ)
    if appimage := env.get("APPIMAGE"):
        # Through the AppImage itself: this window's unpacked copy goes away with it.
        command, env = [appimage], system_env()
    elif getattr(sys, "frozen", False):
        command = [sys.executable]
    else:
        command = [sys.executable, "-m", "mosaicplayer"]
        root = str(Path(__file__).resolve().parent.parent)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [root, env.get("PYTHONPATH")]))
    command.append("--new-window")
    if entry is not None:
        command += ["--moved-video", entry_to_json(entry)]
    return command, env


def open_new_window(entry: Entry | None = None) -> bool:
    command, env = new_window_command(entry)
    process = QProcess()
    process.setProgram(command[0])
    process.setArguments(command[1:])
    environment = QProcessEnvironment()
    for key, value in env.items():
        environment.insert(key, value)
    process.setProcessEnvironment(environment)
    result = process.startDetached()
    return bool(result[0] if isinstance(result, tuple) else result)
