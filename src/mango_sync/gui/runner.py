"""Starts worker processes and turns their output into Qt signals."""

import json
import os
import sys

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal
from PySide6.QtNetwork import QTcpSocket


def python_exe():
    """python.exe also when the app itself runs under pythonw.exe (no console)."""
    exe = os.path.join(os.path.dirname(sys.executable), "python.exe")
    return exe if os.path.exists(exe) else sys.executable


class Job(QObject):
    event = Signal(dict)
    finished = Signal(int)

    def __init__(self, kind, params=None, settings=None, parent=None):
        super().__init__(parent)
        self.kind, self.params, self.settings = kind, params or {}, settings
        self.stopped, self.failure, self._buffer = False, None, b""
        self.process = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        self.process.setProcessEnvironment(env)
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.readyReadStandardError.connect(self.process.readAllStandardError)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._error)

    def start(self):
        job = {"kind": self.kind, "params": self.params}
        if self.settings is not None:
            job["settings"] = self.settings.to_dict()
        self.process.start(python_exe(), ["-m", "mango_sync.worker"])
        self.process.write((json.dumps(job) + "\n").encode("utf-8"))

    def stop(self):
        self.stopped = True
        self.process.kill()

    @property
    def running(self):
        return self.process.state() != QProcess.NotRunning

    def _read(self):
        self._buffer += bytes(self.process.readAllStandardOutput())
        *lines, self._buffer = self._buffer.split(b"\n")
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event["type"] == "failed":
                self.failure = event
            self.event.emit(event)

    def _finished(self, code, _status):
        self._read()
        self.finished.emit(-1 if self.stopped else code)

    def _error(self, error):
        if error == QProcess.FailedToStart:
            self.failure = {"reason": "The worker could not be started. Run Install.bat again."}
            self.finished.emit(1)


class Queue(QObject):
    """One transfer at a time; the rest wait in line."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current, self.waiting = None, []

    def add(self, job):
        self.waiting.append(job)
        self._next()
        self.changed.emit()

    def remove(self, job):
        if job in self.waiting:
            self.waiting.remove(job)
            self.changed.emit()

    def _next(self):
        if self.current is None and self.waiting:
            self.current = self.waiting.pop(0)
            self.current.finished.connect(self._done)
            self.current.start()

    def _done(self, _code):
        self.current = None
        self._next()
        self.changed.emit()


class PortCheck(QObject):
    """Can this PC reach ManGO? (Off campus: only after access.kuleuven.be.)"""

    result = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.socket = None

    def start(self, host, port):
        if self.socket is not None:
            return
        self.socket = QTcpSocket(self)
        self.socket.connected.connect(lambda: self._done(True))
        self.socket.errorOccurred.connect(lambda *_: self._done(False))
        QTimer.singleShot(5000, self._timeout)
        self.socket.connectToHost(host, port)

    def _timeout(self):
        if self.socket is not None:
            self._done(False)

    def _done(self, ok):
        if self.socket is None:
            return
        s, self.socket = self.socket, None
        s.abort()
        s.deleteLater()
        self.result.emit(ok)
