"""One MosaicPlayer per user: a second launch adds its videos to the open window.

The first plain launch holds a lock file and listens on a local socket. A later
launch (from a terminal, the file manager or another app) sends it the paths
it was given, as one JSON line, waits for "ok" and exits. The lock decides who
listens, so two launches at once can't both take the socket; it is released
when the process ends, even after a crash.
"""

import json
import logging
import os
import sys
import time

from PySide6.QtCore import QDir, QLockFile, QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger(__name__)

MAX_MESSAGE = 16 * 1024 * 1024


def instance_name() -> str:
    """Per-user socket name (MOSAICPLAYER_INSTANCE overrides it, for tests)."""
    if name := os.environ.get("MOSAICPLAYER_INSTANCE"):
        return name
    if sys.platform == "win32":
        return f"mosaicplayer-{os.environ.get('USERNAME', 'user')}"
    # A full path: QLocalServer would otherwise put it in the shared /tmp.
    folder = os.environ.get("XDG_RUNTIME_DIR") or QDir.tempPath()
    return os.path.join(folder, f"mosaicplayer-{os.getuid()}")


def _lock_path(name: str) -> str:
    return name + ".lock" if os.path.isabs(name) else os.path.join(QDir.tempPath(), name + ".lock")


def absolute(item: str) -> str:
    """The receiving process has its own working directory: send full paths."""
    return item if "://" in item else os.path.abspath(os.path.expanduser(item))


def send(name: str, paths: list[str], timeout_ms=3000) -> bool:
    """Hand paths to the running instance; True once it confirmed."""
    sock = QLocalSocket()
    sock.connectToServer(name)
    if not sock.waitForConnected(timeout_ms):
        return False
    sock.write(json.dumps({"open": paths}).encode() + b"\n")
    if not sock.waitForBytesWritten(timeout_ms):
        return False
    reply = b""
    while b"\n" not in reply and sock.waitForReadyRead(timeout_ms):
        reply += bytes(sock.readAll())
    sock.disconnectFromServer()
    return reply.startswith(b"ok")


class SingleInstance:
    def __init__(self, name: str | None = None):
        self.name = name or instance_name()
        self._lock = QLockFile(_lock_path(self.name))
        self._lock.setStaleLockTime(0)  # stale only when its process is gone
        self._server: QLocalServer | None = None
        self.primary = False

    def claim(self) -> bool:
        """Become the instance that receives other launches, if none is running."""
        if not self.primary:
            self.primary = self._lock.tryLock(0)
        return self.primary

    def forward(self, paths: list[str], wait_s=15.0) -> bool:
        """Send paths to the running instance. False when there is none to
        reach: then this process has claimed the lock if it could.

        The running instance may still be starting (it listens once its window
        is up), so keep trying for a while.
        """
        deadline = time.monotonic() + wait_s
        while True:
            if send(self.name, paths):
                return True
            if self.claim() or time.monotonic() > deadline:
                return False
            time.sleep(0.1)

    def listen(self, on_open) -> bool:
        """Call on_open(paths) for each later launch (an empty list: just show the window)."""
        QLocalServer.removeServer(self.name)  # a crashed instance's socket
        self._server = QLocalServer()
        self._server.setSocketOptions(QLocalServer.UserAccessOption)
        if not self._server.listen(self.name):
            log.warning("Other launches can't reach this window: %s", self._server.errorString())
            self._server = None
            return False
        self._server.newConnection.connect(lambda: self._accept(on_open))
        return True

    def _accept(self, on_open):
        while self._server and (sock := self._server.nextPendingConnection()):
            buffer = bytearray()
            sock.disconnected.connect(sock.deleteLater)
            sock.readyRead.connect(lambda s=sock, b=buffer: self._read(s, b, on_open))

    def _read(self, sock: QLocalSocket, buffer: bytearray, on_open):
        buffer += bytes(sock.readAll())
        if b"\n" not in buffer:
            if len(buffer) > MAX_MESSAGE:
                sock.abort()
            return
        try:
            paths = json.loads(buffer.split(b"\n", 1)[0])["open"]
            if not (isinstance(paths, list) and all(isinstance(p, str) for p in paths)):
                raise ValueError("not a list of paths")
        except (ValueError, KeyError, TypeError) as e:
            log.warning("Ignored a message from another launch: %s", e)
            sock.write(b"error\n")
            return
        finally:
            buffer.clear()  # one message per connection
        sock.write(b"ok\n")
        sock.flush()
        # After answering: opening many videos can ask a question first.
        QTimer.singleShot(0, lambda: on_open(paths))

    def close(self):
        if self._server:
            self._server.close()
            self._server = None
        if self.primary:
            self._lock.unlock()
            self.primary = False
