"""JSON-line transport for long-lived local Qt subprocess workers."""
import json

from PyQt6.QtCore import QObject, QProcess


class JsonLineRpcClient(QObject):
    """Own the byte stream; replay and placement choose their own scheduling."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = QProcess(self)
        self.buffer = bytearray()
        self.diagnostics = ''

    @staticmethod
    def encode(message, *, allow_nan=True):
        return json.dumps(message, allow_nan=allow_nan).encode() + b'\n'

    def write(self, message):
        self.process.write(self.encode(message))

    def responses(self):
        self.buffer.extend(bytes(self.process.readAllStandardOutput()))
        while b'\n' in self.buffer:
            line, _, tail = self.buffer.partition(b'\n')
            self.buffer[:] = tail
            try:
                value = json.loads(line)
            except ValueError:
                value = None
            yield value if isinstance(value, dict) else None

    def read_diagnostics(self, *, limit):
        self.diagnostics = (self.diagnostics + bytes(self.process.readAllStandardError()).decode(errors='replace'))[-limit:]
