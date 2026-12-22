"""Saved Recipe editor state. A buffer is never a runnable configuration."""
import copy
import os
from pathlib import Path
import yaml
from PyQt6.QtCore import Qt,pyqtSignal,QRegularExpression,QIODevice,QSaveFile
from PyQt6.QtGui import QColor,QSyntaxHighlighter,QTextCharFormat
from PyQt6.QtWidgets import QWidget,QVBoxLayout,QPlainTextEdit,QLabel,QDialog,QDialogButtonBox
from .theme import COLORS


def _split_guide(text):
    """Selectors may replace the leading comments, never the saved YAML body."""
    offset = 0
    for line in text.splitlines(keepends=True):
        if line.strip() and not line.lstrip().startswith('#'):
            break
        offset += len(line)
    return text[:offset], text[offset:]


class RecipeEditor(QWidget):
    changed=pyqtSignal()
    def __init__(self,parent=None,*,backend_python=None):
        super().__init__(parent);self.path=None;self.dirty=False;self.state='편집 중'
        self.saved_text = None
        self._data = None
        self.append_owner = None
        self.backend_python=backend_python
        layout=QVBoxLayout(self);self.label=QLabel('저장 Recipe를 선택하세요');self.text=QPlainTextEdit();self.text.setObjectName('codeEditor');layout.addWidget(self.label);layout.addWidget(self.text)
        self.text.textChanged.connect(self.edited)
    def edited(self):
        self._data=None
        self.dirty=True;self.state='편집 중';self.label.setText('편집 중 — 저장한 뒤 검사하세요');self.changed.emit()
    def load(self, path, *, text=None):
        target = Path(path).resolve()
        raw = target.read_bytes()
        original = raw.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')
        if text is not None and _split_guide(text)[1] != _split_guide(original)[1]:
            raise ValueError('불러오는 동안 Recipe가 변경되었습니다. 파일을 다시 선택하세요.')
        self.path = target
        self.saved_text = original
        self.text.setPlainText(original if text is None else text)
        self.dirty = False
        self.remember_append()
        self.state = '저장됨'
        self.label.setText('저장됨 · ' + self.path.name)

    def remember_append(self):
        self.append_owner = None
        try:
            data = self.data()
            if data.get('execution', {}).get('resume'):
                from ..run import append_owner
                self.append_owner = append_owner(self.path.parent/data['output']['directory'])
        except (OSError, ValueError, TypeError, KeyError, AttributeError, yaml.YAMLError):
            # Editing an incomplete draft is allowed. The worker still requires a valid source.
            pass

    def verify_saved(self, path):
        if self.dirty or self.path is None or self.path != Path(path).resolve():
            raise ValueError('화면의 Recipe를 저장하고 다시 적용하세요.')
        if not self.path.is_file():
            raise ValueError(f'Recipe 파일 누락 · {self.path}')

    def data(self):
        if self._data is None:
            result = yaml.safe_load(self.text.toPlainText())
            if not isinstance(result,dict):
                raise ValueError('Recipe는 YAML mapping이어야 합니다')
            self._data = result
        return copy.deepcopy(self._data)

    def display_snapshot(self, data):
        """A running worker keeps its launch values even as the file is edited."""
        if not self.dirty and data != self.data():
            self.set_data(data)
            self.dirty = False
            self.state = '실행 요청'
            self.label.setText('실행 요청 · ' + self.path.name)

    def set_data(self, data, *, template=None):
        """Retain the leading YAML guide when selectors regenerate the mapping."""
        if template is None:
            template = self.text.toPlainText()
        prefix, _ = _split_guide(template)
        if prefix and not prefix.endswith('\n'):
            prefix += '\n'
        self.text.setPlainText(prefix + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
        self._data = copy.deepcopy(data)

    def update(self,fn):
        data = self.data()
        fn(data)
        self.set_data(data)

    def check_save_target(self, target, *, workspace=None):
        """Only a deliberately opened, still-present file is eligible for editing."""
        from ..recipe import output_conflict
        from .paths import protected_destination

        editing = target == self.path and self.saved_text is not None and target.is_file() and not target.is_symlink()
        if not editing and os.path.lexists(target):
            raise ValueError(output_conflict(target))
        if protected_destination(target, backend_python=self.backend_python, workspace=workspace):
            raise ValueError('보존 자료입니다. 다른 이름으로 저장하세요')
        return editing

    def save(self,path=None):
        from .paths import save_new_script

        target=Path(path).absolute() if path else self.path
        if target is None:raise ValueError('저장 위치를 선택하세요')
        content=self.text.toPlainText().encode('utf-8')
        if self.check_save_target(target):
            if target.read_text(encoding='utf-8-sig') != self.saved_text:
                raise ValueError('Recipe가 변경되었습니다. 파일을 다시 불러오거나 다른 이름으로 저장하세요.')
            file=QSaveFile(str(target))
            if not file.open(QIODevice.OpenModeFlag.WriteOnly):
                raise OSError(file.errorString())
            if file.write(content)!=len(content):
                reason=file.errorString()
                file.cancelWriting()
                raise OSError(reason)
            if not file.commit():
                raise OSError(file.errorString())
        else:
            save_new_script(target,content)
        self.saved_text = content.decode('utf-8')
        self.path = target
        self.remember_append()
        self.dirty=False;self.state='저장됨';self.label.setText('저장됨 · '+target.name);self.changed.emit()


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
    def __init__(self, parent, save_and_apply, *, placement=None, backend_python=None):
        super().__init__(parent)
        self.setWindowTitle('Recipe · YAML 편집')
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint)
        self.resize(960, 680)
        layout = QVBoxLayout(self)
        self.editor = RecipeEditor(self, backend_python=backend_python)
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
