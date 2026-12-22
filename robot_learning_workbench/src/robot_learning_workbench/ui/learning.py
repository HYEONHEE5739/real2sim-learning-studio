"""Display the selected Run's official training loss."""
from pathlib import Path
import os
import time
from PyQt6.QtGui import QPainter,QPen,QPolygonF,QColor
from PyQt6.QtCore import QPointF
from PyQt6.QtWidgets import QWidget


class LossChart(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.points = []
        self.output = None
        self.reset_log()
        self.setMinimumHeight(130)

    def reset_log(self):
        self.log_revision = None
        self.offset = 0
        self.pending = b''
        self.tail = b''
        self.entries = []
        self.next_refresh = 0.

    def set_output(self, path):
        self.output = Path(path) if path is not None else None
        self.reset_log()
        self.points = []
        self.update()

    def refresh(self, *, force=False):
        now = time.monotonic()
        if self.output is None or (not force and now < self.next_refresh):
            return
        self.next_refresh = now + .5
        from ..learning.train import loss_log_entries, read_training_metrics
        from ..run import output_auxiliary_path

        try:
            result = self.output / 'training-result.json'
            summary = result if result.is_file() else self.output / 'execution.log'
            if summary.is_file():
                stat = summary.stat()
                revision = ('result', stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
                if revision != self.log_revision:
                    self.points = read_training_metrics(self.output)
                    self.log_revision = revision
                    self.update()
                return
            log = output_auxiliary_path(self.output, '.official.log')
            with log.open('rb') as stream:
                stat = os.fstat(stream.fileno())
                revision = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
                if revision == self.log_revision and not (force and self.pending):
                    return
                if self.log_revision and revision != self.log_revision:
                    same_file = revision[:2] == self.log_revision[:2]
                    if same_file and stat.st_size > self.offset:
                        stream.seek(self.offset - len(self.tail))
                        same_file = stream.read(len(self.tail)) == self.tail
                    else:
                        same_file = False
                    if not same_file:
                        self.offset, self.pending, self.tail = 0, b'', b''
                        self.entries.clear()
                stream.seek(self.offset)
                fragment = stream.read(max(0, stat.st_size - self.offset))
                self.offset += len(fragment)
                self.tail = (self.tail + fragment)[-256:]
                combined = self.pending + fragment
                end = combined.rfind(b'\n') + 1
                if end:
                    self.entries.extend(loss_log_entries(combined[:end].decode(errors='replace')))
                self.pending = combined[end:]
                entries = self.entries
                if force and self.pending:
                    entries = entries + loss_log_entries(self.pending.decode(errors='replace'))
                self.points = read_training_metrics(self.output, entries=entries)
                self.log_revision = revision
        except (OSError, ValueError):
            self.points = []
            self.reset_log()
            self.next_refresh = now + .5
        self.update()

    def paintEvent(self,event):
        painter=QPainter(self);painter.fillRect(self.rect(),QColor('#191a1d'));painter.setPen(QColor('#eeeeee'));painter.drawText(12,18,'공식 Training Loss')
        points = self.points
        if not points:painter.drawText(12,48,'공식 loss 로그 대기');return
        minimum=min(p['loss'] for p in points);maximum=max(p['loss'] for p in points)
        steps = [point['step'] for point in points]
        # Rounded legacy labels may repeat. Keep every observation in log order.
        positions = range(len(steps)) if any(a >= b for a, b in zip(steps, steps[1:])) else steps
        first, last = positions[0], positions[-1]
        poly=QPolygonF([QPointF(25+(self.width()-45)*(x-first)/max(1,last-first),30+(self.height()-55)*(maximum-p['loss'])/max(1e-12,maximum-minimum)) for x,p in zip(positions,points)])
        painter.setPen(QPen(QColor('#0a84ff'),2));painter.drawPolyline(poly)
        for point in poly:painter.drawEllipse(point,3,3)
        latest = points[-1]
        prefix = '≈' if latest.get('approximate') else ''
        painter.setPen(QColor('#eeeeee'));painter.drawText(12,self.height()-8,f"step {prefix}{latest['step']:,} · loss {latest['loss']:.6g}")
