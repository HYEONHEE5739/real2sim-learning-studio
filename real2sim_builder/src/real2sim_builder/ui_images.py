"""Small Qt image previews used by the Studio and Builder dialogs."""
from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QImageReader, QPixmap


def thumbnail(path, width, height):
    reader = QImageReader(str(path))
    size = reader.size()
    if not size.isValid():
        return QPixmap()
    size.scale(QSize(width, height), Qt.AspectRatioMode.KeepAspectRatio)
    reader.setScaledSize(size)
    return QPixmap.fromImage(reader.read())
