"""Lighter copies of heavy videos: command, progress parsing, cache and a real encode."""

import json
import shutil
import subprocess

import pytest

from mosaicplayer.proxy import ProxyMaker, parse_progress, proxy_command, proxy_name, prune_cache


def test_command_scales_short_side_and_caps_fps():
    cmd = proxy_command("in.mkv", "out.part", 720, "libx264")
    vf = cmd[cmd.index("-vf") + 1]
    assert "min(720,iw)" in vf and "min(720,ih)" in vf and "format=yuv420p" in vf
    assert cmd[cmd.index("-fpsmax") + 1] == "60" and cmd[cmd.index("-f") + 1] == "mp4"
    assert "h264_nvenc" in proxy_command("a", "b", 720, "h264_nvenc")


def test_progress_and_names(tmp_path):
    assert parse_progress("frame=3\nout_time_us=1500000\nprogress=continue\n") == 1.5
    assert parse_progress("progress=continue\n") is None
    f = tmp_path / "v.mp4"
    f.write_bytes(b"x")
    assert proxy_name(str(f), 720) != proxy_name(str(f), 480)
    assert proxy_name(str(tmp_path / "missing.mp4"), 720) is None


def test_prune_keeps_recent(tmp_path):
    import os
    for i in range(3):
        p = tmp_path / f"{i}.mp4"
        p.write_bytes(b"x" * 100)
        os.utime(p, (i, i))
    assert prune_cache(tmp_path, limit=150) == 2
    assert [p.name for p in tmp_path.glob("*.mp4")] == ["2.mp4"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_makes_a_lighter_copy(tmp_path):
    from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
    app = QCoreApplication.instance() or QCoreApplication([])
    src = tmp_path / "heavy.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=1080x1920:rate=60", "-t", "2", "-c:v", "libx264",
                    "-preset", "ultrafast", str(src)], check=True)
    maker = ProxyMaker(720, cache_dir=tmp_path / "cache")
    got = []
    loop = QEventLoop()
    maker.ready.connect(lambda *args: (got.append(args), loop.quit()))
    QTimer.singleShot(60000, loop.quit)
    assert maker.request(str(src), 2.0)
    loop.exec()
    app.processEvents()
    assert got, maker.status()
    original, copy = got[0]
    assert original == str(src) and maker.lookup(str(src)) == copy
    info = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height,codec_name", "-of", "json", copy],
        capture_output=True, text=True).stdout)["streams"][0]
    assert (info["width"], info["height"], info["codec_name"]) == (720, 1280, "h264")
    assert not maker.request(str(src))  # already made
