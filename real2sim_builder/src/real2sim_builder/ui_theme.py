"""Qt presentation shared by the Builder and Studio windows."""

COLORS = dict(background='#121315', panel='#191a1d', raised='#26282c',
              border='#2a2b2f', text='#f2f2f4', muted='#a3a5ac',
              accent='#0a84ff', danger='#ed989f')

STYLE = """
QWidget { background: #121315; color: #f2f2f4; font-family: 'Noto Sans CJK KR', 'DejaVu Sans', sans-serif; font-size: 13px; selection-background-color: #204164; selection-color: #f2f2f4; }
QMainWindow, QDialog { background: #121315; }
QLabel, QCheckBox, QRadioButton { background: transparent; }
QLabel:disabled, QCheckBox:disabled { color: #777980; }
QScrollArea, QTabWidget::pane { border: none; background: transparent; }
QTabWidget#studioTabs::tab-bar { alignment: center; }
QTabBar { background: #191a1d; border-radius: 8px; }
QTabBar::tab { color: #a3a5ac; background: #191a1d; border: none; border-radius: 7px; margin: 3px 2px; padding: 7px 17px; font-weight: 500; }
QTabBar::tab:hover { color: #f2f2f4; background: #292b30; }
QTabBar::tab:selected { background: #34363b; color: #ffffff; }
QPushButton, QToolButton { background: #26282c; color: #f2f2f4; border: 1px solid transparent; border-radius: 7px; padding: 6px 11px; min-height: 18px; font-weight: 500; }
QPushButton:hover, QToolButton:hover { background: #33353a; }
QPushButton:pressed, QToolButton:pressed { background: #3e4046; }
QPushButton:focus, QToolButton:focus { border-color: #0a84ff; }
QPushButton:checked, QToolButton:checked { background: #293e55; color: #badcff; }
QPushButton#primaryAction { background: #0a84ff; color: #071723; font-weight: 700; }
QPushButton#primaryAction:hover { background: #349aff; }
QPushButton#primaryAction:pressed { background: #0075e8; }
QPushButton#primaryAction:focus { border-color: #b6dcff; }
QPushButton#stopAction { background: #382629; color: #ed989f; }
QPushButton#stopAction:hover { background: #493033; color: #ffc4c9; }
QPushButton#ghostAction { background: transparent; color: #c2c4ca; padding: 3px 8px; }
QPushButton#ghostAction:hover, QPushButton#ghostAction:checked { background: #26282c; color: #ffffff; }
QPushButton:disabled, QToolButton:disabled,
QPushButton#primaryAction:disabled, QPushButton#stopAction:disabled { background: #222328; color: #817f86; }
QPushButton#ghostAction:disabled { background: transparent; color: #777980; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateTimeEdit { background: #26282c; color: #f2f2f4; border: 1px solid transparent; border-radius: 7px; padding: 5px 8px; min-height: 20px; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus { border-color: #0a84ff; }
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled { color: #82848b; background: #202125; }
QComboBox { padding-right: 23px; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: top right; width: 20px; border: none; }
QComboBox QAbstractItemView { background: #26282c; color: #f2f2f4; border: 1px solid #2a2b2f; outline: none; }
QComboBox QAbstractItemView::item { min-height: 28px; padding: 3px 6px; }
QComboBox QAbstractItemView::item:selected { background: #293e55; color: #badcff; }
QPlainTextEdit, QTextEdit, QTextBrowser { background: #191a1d; color: #f2f2f4; border: 1px solid #2a2b2f; border-radius: 7px; padding: 6px; }
QPlainTextEdit#codeEditor, QPlainTextEdit#console { font-family: 'DejaVu Sans Mono', 'Noto Sans Mono', monospace; }
QListWidget, QTreeWidget, QTableView, QTableWidget { background: #191a1d; alternate-background-color: #202125; border: none; border-radius: 7px; padding: 2px; gridline-color: #2a2b2f; outline: none; }
QListWidget::item, QTreeWidget::item { padding: 5px; border-radius: 5px; }
QListWidget::item:selected, QTreeWidget::item:selected, QTableView::item:selected { background: #293e55; color: #e4f2ff; }
QListWidget::item:hover, QTreeWidget::item:hover { background: #2a2b2f; }
QHeaderView { background: transparent; }
QHeaderView::section { background: #26282c; color: #d6d7dc; border: none; border-bottom: 1px solid #2a2b2f; padding: 5px 7px; font-size: 12px; }
QTableCornerButton::section { background: #26282c; border: none; }
QGroupBox { background: #191a1d; border: none; border-radius: 8px; margin-top: 15px; padding: 10px 9px 8px; font-weight: 500; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #e1e2e6; }
QWidget#dashboardHeader, QWidget#navigationPanel, QWidget#settingsContent,
QWidget#settingCard, QWidget#actionCard, QWidget#logCard, QScrollArea#settingsPanel { background: #191a1d; border: none; border-radius: 8px; }
QWidget#workspaceCanvas { background: transparent; }
QWidget#previewCard { background: transparent; border: none; }
QLabel#cameraView { background: #0e0f11; color: #9e9fa5; border: none; border-radius: 7px; }
QLabel#cameraHud { background: rgba(0,0,0,140); color: #f2f2f4; border-radius: 4px; padding: 3px 6px; font-size: 12px; font-weight: 500; }
QLabel#jointCard { background: #191a1d; color: #dedfe3; border-radius: 6px; padding: 4px 3px; font-size: 12px; }
QLabel#dashboardTitle { color: #f2f2f4; font-size: 23px; font-weight: 650; padding: 1px 0; }
QLabel#eyebrow { color: #a3a5ac; font-size: 11px; font-weight: 500; }
QLabel#sectionTitle { font-size: 16px; font-weight: 600; }
QLabel#mutedLabel, QLabel#safetyBanner { color: #a3a5ac; font-size: 12px; }
QLabel#taskBadge { background: #293e55; color: #badcff; border-radius: 7px; padding: 6px; }
QListWidget#stageNavigation { background: transparent; padding: 0; }
QListWidget#stageNavigation::item { color: #c2c4ca; padding: 8px 7px; margin: 2px 0; }
QListWidget#stageNavigation::item:selected { background: #303239; color: #ffffff; }
QSplitter::handle { background: transparent; width: 4px; height: 4px; }
QSplitter::handle:hover { background: #34363b; }
QScrollBar:vertical { background: transparent; width: 7px; margin: 2px 0; }
QScrollBar:horizontal { background: transparent; height: 7px; margin: 0 2px; }
QScrollBar::handle { background: #44464c; border-radius: 3px; }
QScrollBar::handle:vertical { min-height: 24px; }
QScrollBar::handle:horizontal { min-width: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; border: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QCheckBox, QRadioButton { spacing: 7px; }
QCheckBox::indicator { width: 15px; height: 15px; border: 1px solid #656771; border-radius: 4px; background: #26282c; }
QCheckBox::indicator:checked { background: #0a84ff; border-color: #0a84ff; }
QCheckBox#jointCorrectionSwitch::indicator, QCheckBox#jointCorrectionSwitch::indicator:checked { width: 32px; height: 18px; border: none; background: transparent; }
QRadioButton::indicator { width: 15px; height: 15px; border: 1px solid #656771; border-radius: 8px; background: #26282c; }
QRadioButton::indicator:checked { background: #0a84ff; border: 3px solid #34363b; }
QSlider::groove:horizontal { height: 4px; background: #44464c; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #0a84ff; border-radius: 2px; }
QSlider::handle:horizontal { background: #d2e7ff; width: 12px; margin: -5px 0; border-radius: 6px; }
QProgressBar { background: #26282c; color: #f2f2f4; border: none; border-radius: 5px; text-align: center; min-height: 16px; }
QProgressBar::chunk { background: #0a84ff; border-radius: 4px; }
QStatusBar { background: #121315; color: #a3a5ac; border-top: 1px solid #2a2b2f; font-size: 11px; }
QStatusBar::item { border: none; }
QToolTip { background: #26282c; color: #f2f2f4; border: 1px solid #2a2b2f; padding: 5px 7px; }
QMenu, QMenuBar { background: #191a1d; color: #f2f2f4; border: 1px solid #2a2b2f; }
QMenu::item { padding: 6px 15px; }
QMenu::item:selected { background: #293e55; color: #e4f2ff; }
"""


def apply_style(widget):
    """Use a dark palette for controls with platform-painted subparts."""
    from PyQt6.QtGui import QColor,QPalette
    palette = widget.palette()
    for role, color in {
        QPalette.ColorRole.Window: COLORS['background'],
        QPalette.ColorRole.WindowText: COLORS['text'],
        QPalette.ColorRole.Base: COLORS['panel'],
        QPalette.ColorRole.Text: COLORS['text'],
        QPalette.ColorRole.Button: COLORS['raised'],
        QPalette.ColorRole.ButtonText: COLORS['text'],
        QPalette.ColorRole.Highlight: COLORS['accent'],
        QPalette.ColorRole.HighlightedText: '#071723',
        QPalette.ColorRole.PlaceholderText: COLORS['muted'],
    }.items():
        palette.setColor(role,QColor(color))
    palette.setColor(QPalette.ColorGroup.Disabled,QPalette.ColorRole.ButtonText,QColor('#82848b'))
    widget.setPalette(palette)
    widget.setStyleSheet(STYLE)
