"""Shared Studio chrome. Styling never changes camera or simulation RGB."""

from real2sim_builder.ui_theme import COLORS, STYLE, apply_style


RECIPE_PANEL_STYLE = """
QWidget#recipePanel { background: #191a1d; }
QLabel#settingsHeading { color: #eceef2; font-weight: 650; }
QFrame#settingsRule { background: #393c42; border: none; }
QLabel#fieldTitle, QLabel#revisionNote { color: #b3b6bd; font-size: 12px; }
QLineEdit#scriptName { background: transparent; color: #bcc2cb; padding: 1px 3px; }
QComboBox#scenePicker { padding-right: 2px; }
QPushButton#loadRecipe { background: #243447; color: #c9e4ff; text-align: left; }
QPushButton#loadRecipe:hover { background: #30465e; }
QPushButton#panelTool { background: transparent; color: #c5cbd3; border: 1px solid #40454d;
    padding: 3px 5px; font-size: 12px; }
QPushButton#panelTool:hover { background: #272d35; color: #ffffff; }
QPushButton#panelTool:focus, QPushButton#loadRecipe:focus { border-color: #69aef6; }
QPushButton#panelTool:disabled, QPushButton#loadRecipe:disabled { color: #82848b; }
QPushButton#pathInput { text-align: left; padding: 3px 6px; }
*[inputState="missing"] { border-left: 2px solid #E09F3E; }
*[inputState="ready"] { border-left: 2px solid #3FB950; }
*[inputState="optional"] { border-left: 2px solid #626772; color: #b3b6bd; }
QLabel#fieldState { border: none; font-size: 11px; }
QLabel#fieldState[inputState="missing"] { color: #E09F3E; }
QLabel#fieldState[inputState="ready"] { color: #3FB950; }
QLabel#fieldState[inputState="optional"] { color: #a3a5ac; }
"""


def action_icon(kind):
    """Small vector glyphs in the native Qt renderer; no raster downloads."""
    from PyQt6.QtCore import Qt,QRectF,QPointF
    from PyQt6.QtGui import QIcon,QPixmap,QPainter,QPainterPath,QPen,QColor
    icon=QIcon()
    for mode,color in[(QIcon.Mode.Normal,'#f2f2f4'),(QIcon.Mode.Disabled,'#82848b')]:
        pix=QPixmap(48,48);pix.fill(Qt.GlobalColor.transparent);pix.setDevicePixelRatio(2)
        painter=QPainter(pix);painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(color),1.6,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap,Qt.PenJoinStyle.RoundJoin))
        if kind=='capture':
            path=QPainterPath();path.moveTo(4,7);path.lineTo(8,7);path.lineTo(10,4);path.lineTo(15,4);path.lineTo(17,7);path.lineTo(20,7);path.quadTo(22,7,22,9);path.lineTo(22,19);path.quadTo(22,21,20,21);path.lineTo(4,21);path.quadTo(2,21,2,19);path.lineTo(2,9);path.quadTo(2,7,4,7)
            painter.drawPath(path);painter.drawEllipse(QRectF(8,10,8,8))
        elif kind=='record':
            painter.drawEllipse(QRectF(3,3,18,18))
            painter.setBrush(QColor('#f26969' if mode==QIcon.Mode.Normal else '#82848b'))
            painter.drawEllipse(QRectF(7,7,10,10))
        elif kind=='stop':painter.drawRoundedRect(QRectF(5,5,14,14),2,2)
        else:
            painter.translate(12,12);painter.rotate(40)
            painter.drawRoundedRect(QRectF(-3.5,-10,7,12),3.5,3.5);painter.drawRoundedRect(QRectF(-3.5,-2,7,12),3.5,3.5);painter.drawLine(QPointF(0,-3),QPointF(0,3))
        painter.end();icon.addPixmap(pix,mode)
    return icon
