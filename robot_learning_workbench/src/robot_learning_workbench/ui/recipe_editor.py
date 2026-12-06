"""Saved Recipe editor state. A buffer is never a runnable configuration."""
from pathlib import Path
import yaml
from PyQt6.QtCore import Qt,pyqtSignal,QRegularExpression,QIODevice,QSaveFile
from PyQt6.QtGui import QColor,QSyntaxHighlighter,QTextCharFormat
from PyQt6.QtWidgets import QWidget,QVBoxLayout,QPlainTextEdit,QLabel,QDialog,QDialogButtonBox
from .theme import COLORS


class RecipeEditor(QWidget):
    changed=pyqtSignal()
    def __init__(self,parent=None):
        super().__init__(parent);self.path=None;self.dirty=False;self.state='편집 중'
        layout=QVBoxLayout(self);self.label=QLabel('저장 Recipe를 선택하세요');self.text=QPlainTextEdit();self.text.setObjectName('codeEditor');layout.addWidget(self.label);layout.addWidget(self.text)
        self.text.textChanged.connect(self.edited)
    def edited(self):
        self.dirty=True;self.state='편집 중';self.label.setText('편집 중 — 저장한 뒤 검사하세요');self.changed.emit()
    def load(self, path, *, text=None):
        self.path = Path(path).resolve()
        self.text.setPlainText(self.path.read_text() if text is None else text)
        self.dirty = False
        self.state = '저장됨'
        self.label.setText('저장됨 · ' + self.path.name)
    def data(self):
        result=yaml.safe_load(self.text.toPlainText())
        if not isinstance(result,dict):raise ValueError('Recipe는 YAML mapping이어야 합니다')
        return result

    def set_data(self, data, *, template=None):
        """Retain the leading YAML guide when selectors regenerate the mapping."""
        if template is None:
            template = self.text.toPlainText()
        header = []
        for line in template.splitlines(keepends=True):
            if line.strip() and not line.lstrip().startswith('#'):
                break
            header.append(line)
        prefix = ''.join(header)
        if prefix and not prefix.endswith('\n'):
            prefix += '\n'
        self.text.setPlainText(prefix + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))

    def update(self,fn):
        data = self.data()
        fn(data)
        self.set_data(data)
    def save(self,path=None):
        target=Path(path).resolve() if path else self.path
        if target is None:raise ValueError('저장 위치를 선택하세요')
        # Never overwrite historical evidence or original project Recipes.
        from .paths import protected_destination
        from .jobs import BackendJob
        owner=self.parentWidget();backend=None
        while owner is not None:
            backend=getattr(owner,'backend_python',None)or getattr(owner,'python',None)
            if not backend:
                backend=next((child.python for child in owner.children()if isinstance(child,BackendJob)),None)
            if backend:break
            owner=owner.parentWidget()
        if protected_destination(target,backend_python=backend) or ('docs' in target.parts and 'evidence' in target.parts and target.exists()):
            raise ValueError('보존 자료입니다. 다른 이름으로 저장하세요')
        target.parent.mkdir(parents=True,exist_ok=True)
        file=QSaveFile(str(target))
        if not file.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(file.errorString())
        content=self.text.toPlainText().encode('utf-8')
        if file.write(content)!=len(content):
            reason=file.errorString()
            file.cancelWriting()
            raise OSError(reason)
        if not file.commit():
            raise OSError(file.errorString())
        self.path=target;self.dirty=False;self.state='저장됨';self.label.setText('저장됨 · '+target.name);self.changed.emit()


class RecipeSyntaxHighlighter(QSyntaxHighlighter):
    """Give standalone comments and mapping keys distinct colors in Recipe YAML."""
    def __init__(self, document):
        super().__init__(document)
        self.rules = (
            (QRegularExpression(r'^\s*#.*$'), self.foreground(COLORS['muted'])),
            (QRegularExpression(r'^\s*(?:-\s+)?([\w.-]+)(?=:(?:\s|$))'),
             self.foreground(COLORS['accent'])),
        )

    @staticmethod
    def foreground(color):
        style = QTextCharFormat()
        style.setForeground(QColor(color))
        return style

    def highlightBlock(self, text):
        for pattern, style in self.rules:
            match = pattern.match(text)
            if match.hasMatch():
                group = pattern.captureCount()
                self.setFormat(match.capturedStart(group), match.capturedLength(group), style)
                break


class RecipeEditorDialog(QDialog):
    def __init__(self, parent, save_and_apply, *, placement=None):
        super().__init__(parent)
        self.setWindowTitle('Recipe · YAML 편집')
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint)
        self.resize(960, 680)
        layout = QVBoxLayout(self)
        self.editor = RecipeEditor(self)
        self.highlighter = RecipeSyntaxHighlighter(self.editor.text.document())
        layout.addWidget(self.editor, 1)
        buttons = QDialogButtonBox(self)
        close_button = buttons.addButton('닫기', QDialogButtonBox.ButtonRole.RejectRole)
        self.save_button = buttons.addButton('저장 및 적용', QDialogButtonBox.ButtonRole.ActionRole)
        self.save_button.setObjectName('primaryAction')
        for button in (close_button, self.save_button):
            button.setAutoDefault(False)
        buttons.rejected.connect(self.close)
        self.save_button.clicked.connect(save_and_apply)
        if placement is not None:
            self.placement_button = buttons.addButton('3D 물체 배치', QDialogButtonBox.ButtonRole.ActionRole)
            self.placement_button.setAutoDefault(False)
            self.placement_button.clicked.connect(placement)
        else:
            self.placement_button = None
        layout.addWidget(buttons)

    def show_error(self, message):
        if self.isVisible():
            self.editor.label.setText(message)

    def set_busy(self, busy):
        self.editor.setEnabled(not busy)
        self.save_button.setEnabled(not busy)
        if self.placement_button is not None:
            self.placement_button.setEnabled(not busy)
