"""Display the selected Run's official training loss."""
from pathlib import Path
from PyQt6.QtGui import QPainter,QPen,QPolygonF,QColor
from PyQt6.QtCore import QPointF
from PyQt6.QtWidgets import QWidget


class LossChart(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.points = []
        self.output = None
        self.log_revision = None
        self.setMinimumHeight(130)

    def set_output(self, path):
        self.output = Path(path) if path is not None else None
        self.log_revision = None
        self.points = []
        self.update()

    def refresh(self):
        if self.output is None:
            return
        from ..learning.train import read_training_metrics

        log = self.output.with_name(self.output.name + '.official.log')
        try:
            stat = log.stat()
            revision = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
            if revision == self.log_revision:
                return
            self.points = read_training_metrics(self.output)
            self.log_revision = revision
        except OSError:
            if not self.points:
                return
            self.points = []
            self.log_revision = None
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
