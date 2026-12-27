"""A second launch hands its videos to the running MosaicPlayer instead of opening a window."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def app():
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def name(tmp_path):
    # Unix socket paths are limited to ~100 characters.
    return f"/tmp/mp-test-{os.getpid()}-{tmp_path.name}"


def launch(name, *args, cwd):
    """`mosaicplayer args` in its own process, as a file manager would start it."""
    env = {**os.environ, "MOSAICPLAYER_INSTANCE": name,
           "PYTHONPATH": str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    return subprocess.Popen([sys.executable, "-m", "mosaicplayer", *args], cwd=cwd, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def wait(app, proc, timeout=20):
    end = time.monotonic() + timeout
    while proc.poll() is None and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    if proc.poll() is None:
        proc.kill()
        pytest.fail("the second launch did not exit")
    for _ in range(20):  # the paths are handed over just after the reply
        app.processEvents()
        time.sleep(0.01)
    return proc.returncode, proc.stdout.read().decode()


def test_plain_open_only_without_options():
    from mosaicplayer.__main__ import build_parser, is_plain_open
    parser = build_parser()
    for argv in ([], ["a.mp4", "folder"]):
        assert is_plain_open(parser, parser.parse_args(argv)), argv
    for argv in (["--layout", "rows", "a.mp4"], ["--fullscreen"], ["--gap", "0", "a.mp4"],
                 ["--debug", "a.mp4"], ["--quit-after", "5", "a.mp4"]):
        assert not is_plain_open(parser, parser.parse_args(argv)), argv


def test_second_launch_forwards_absolute_paths(app, name, tmp_path):
    from mosaicplayer.instance import SingleInstance
    first = SingleInstance(name)
    assert first.claim()
    received = []
    assert first.listen(received.append)
    try:
        (tmp_path / "sub").mkdir()
        code, output = wait(app, launch(name, "a.mp4", "sub", "https://example.com/v.mp4",
                                        cwd=tmp_path))
        assert code == 0, output
        assert received == [[str(tmp_path / "a.mp4"), str(tmp_path / "sub"),
                             "https://example.com/v.mp4"]]

        # No videos: the running window is only brought to the front.
        code, output = wait(app, launch(name, cwd=tmp_path))
        assert code == 0, output
        assert received[-1] == []
    finally:
        first.close()


def test_one_owner_at_a_time(app, name):
    from mosaicplayer.instance import SingleInstance
    first, second = SingleInstance(name), SingleInstance(name)
    assert first.claim()
    assert not second.claim()
    # The first is still starting (not listening yet): the second gives up after a while.
    started = time.monotonic()
    assert not second.forward(["/x.mp4"], wait_s=0.3)
    assert time.monotonic() - started >= 0.3
    assert not second.primary
    first.close()
    # Once the first is gone, the next launch takes over.
    assert not second.forward(["/x.mp4"], wait_s=5)
    assert second.primary
    assert second.listen(lambda paths: None)  # clears the old socket file
    second.close()
