"""Shared visual theme, window helpers, and screen clamping utilities."""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication, QGraphicsDropShadowEffect, QWidget


FONT_FAMILY = '"Segoe UI", "Microsoft YaHei UI", "PingFang SC", sans-serif'
_CHECKMARK_URL = (Path(__file__).resolve().parent / "check_white.png").as_posix()
_CHEVRON_DOWN_URL = (Path(__file__).resolve().parent / "chevron_down.png").as_posix()


def apply_light_app_theme(app: QApplication) -> None:
    """Use Fusion style + clean light palette to prevent Windows 11 dark-popup artifacts in Qt6."""
    app.setStyle("Fusion")

    style_hints = app.styleHints()
    if hasattr(style_hints, "setColorScheme") and hasattr(Qt, "ColorScheme"):
        try:
            style_hints.setColorScheme(Qt.ColorScheme.Light)
        except Exception:
            pass

    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#FFFFFF"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#0F172A"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#FFFFFF"))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#F8FAFC"))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor("#FFFFFF"))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor("#1E293B"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#0F172A"))
    palette.setColor(QPalette.ColorRole.Button, QColor("#F8FAFC"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("#0F172A"))
    palette.setColor(QPalette.ColorRole.BrightText, QColor("#FFFFFF"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor("#EFF6FF"))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#1D4ED8"))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor("#94A3B8"))
    app.setPalette(palette)
    app.setStyleSheet(
        f"""
        QToolTip {{
            background-color: #FFFFFF;
            color: #1E293B;
            border: 1px solid #CBD5E1;
            border-radius: 6px;
            padding: 5px 8px;
            font-family: {FONT_FAMILY};
            font-size: 12px;
        }}
        """
    )


def apply_drop_shadow(
    widget: QWidget,
    blur_radius: int = 24,
    offset_y: int = 6,
    alpha: int = 42,
) -> QGraphicsDropShadowEffect:
    """Attach a soft elevation shadow to a card/window container."""
    shadow = QGraphicsDropShadowEffect(widget)
    shadow.setBlurRadius(blur_radius)
    shadow.setOffset(0, offset_y)
    shadow.setColor(QColor(15, 23, 42, alpha))
    widget.setGraphicsEffect(shadow)
    return shadow


def apply_win32_no_activate(widget: QWidget) -> None:
    """Apply WS_EX_NOACTIVATE on Windows so clicking never steals focus from external apps."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        gwl_exstyle = -20
        ws_ex_noactivate = 0x08000000
        ws_ex_toolwindow = 0x00000080

        user32 = ctypes.windll.user32
        is_64bit = sys.maxsize > 2**32
        if is_64bit:
            get_long = user32.GetWindowLongPtrW
            set_long = user32.SetWindowLongPtrW
            get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
            get_long.restype = ctypes.c_ssize_t
            set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
            set_long.restype = ctypes.c_ssize_t
        else:
            get_long = user32.GetWindowLongW
            set_long = user32.SetWindowLongW
            get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
            get_long.restype = ctypes.c_long
            set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
            set_long.restype = ctypes.c_long

        current_style = get_long(hwnd, gwl_exstyle)
        new_style = current_style | ws_ex_noactivate | ws_ex_toolwindow
        if new_style != current_style:
            set_long(hwnd, gwl_exstyle, new_style)
    except Exception:
        pass


def clamp_point_to_screen(anchor: QPoint, widget_size: QSize, margin: int = 12) -> QPoint:
    """Keep a floating popup cleanly inside the active monitor's available geometry."""
    screen = QGuiApplication.screenAt(anchor) or QGuiApplication.primaryScreen()
    if screen is None:
        return anchor

    avail = screen.availableGeometry()
    x = max(avail.left() + margin, min(anchor.x(), avail.right() - widget_size.width() - margin))
    y = max(avail.top() + margin, min(anchor.y(), avail.bottom() - widget_size.height() - margin))
    return QPoint(x, y)


MAIN_PANEL_QSS = f"""
QWidget#MainCard {{
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 14px;
    font-family: {FONT_FAMILY};
}}
QWidget#MainCard[maximized="true"] {{
    border: none;
    border-radius: 0px;
}}

QLabel#TitleLabel {{
    color: #0F172A;
    font-size: 14px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
}}

QLabel#BadgeLabel {{
    color: #1D4ED8;
    background-color: #EFF6FF;
    border: 1px solid #BFDBFE;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 500;
}}
QLabel#OfflineBadgeLabel {{
    color: #B45309;
    background-color: #FEF3C7;
    border: 1px solid #FDE68A;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}}
QLabel#LookupStatusChip {{
    color: #0369A1;
    background-color: #F0F9FF;
    border: 1px solid #BAE6FD;
    border-radius: 7px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 500;
}}
QLabel#LookupStatusChip[disabled_state="true"] {{
    color: #94A3B8;
    background-color: #F1F5F9;
    border: 1px solid #E2E8F0;
}}

QLabel#SectionLabel {{
    color: #64748B;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.4px;
}}

QPushButton#TitleChatBtn {{
    background-color: #EFF6FF;
    color: #1D4ED8;
    border: 1px solid #BFDBFE;
    border-radius: 8px;
    font-size: 11.5px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 3px 9px;
}}
QPushButton#TitleChatBtn:hover {{
    background-color: #DBEAFE;
    border-color: #93C5FD;
    color: #1E40AF;
}}
QPushButton#TitleChatBtn:pressed {{
    background-color: #BFDBFE;
}}
QPushButton#TitleTranscribeBtn {{
    background-color: #ECFDF5;
    color: #047857;
    border: 1px solid #A7F3D0;
    border-radius: 8px;
    font-size: 11.5px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 3px 9px;
}}
QPushButton#TitleTranscribeBtn:hover {{
    background-color: #D1FAE5;
    border-color: #6EE7B7;
    color: #065F46;
}}
QPushButton#TitleTranscribeBtn:pressed {{
    background-color: #A7F3D0;
}}
QPushButton#MicBtn {{
    background-color: #FFFFFF;
    color: #1D4ED8;
    border: 1px solid #BFDBFE;
    border-radius: 7px;
    font-size: 11px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 3px 9px;
}}
QPushButton#MicBtn:hover {{
    background-color: #EFF6FF;
    border-color: #60A5FA;
}}
QPushButton#MicBtn[recording="true"] {{
    background-color: #FEE2E2;
    color: #DC2626;
    border: 1px solid #FCA5A5;
}}
QPushButton#MicBtn[recording="true"]:hover {{
    background-color: #FECACA;
    border-color: #F87171;
}}
QPushButton#MicBtn:disabled {{
    color: #94A3B8;
    background-color: #F8FAFC;
    border-color: #E2E8F0;
}}
QPushButton#TitleIconBtn {{
    background-color: transparent;
    border: none;
    border-radius: 7px;
    color: #64748B;
    font-size: 14px;
    font-weight: 600;
}}
QPushButton#TitleIconBtn:hover {{
    background-color: #F1F5F9;
    color: #0F172A;
}}
QPushButton#TitleCloseBtn {{
    background-color: transparent;
    border: none;
    border-radius: 7px;
    color: #64748B;
    font-size: 15px;
    font-weight: 600;
}}
QPushButton#TitleCloseBtn:hover {{
    background-color: #FEE2E2;
    color: #DC2626;
}}

QTextEdit#SourceInput {{
    background-color: #F8FAFC;
    border: 1.5px solid #E2E8F0;
    border-radius: 11px;
    color: #0F172A;
    font-size: 14px;
    font-family: {FONT_FAMILY};
    padding: 10px 12px 46px 12px;
    selection-background-color: #BFDBFE;
    selection-color: #0F172A;
}}
QTextEdit#SourceInput:focus {{
    background-color: #FFFFFF;
    border-color: #3B82F6;
}}

QTextEdit#TargetOutput {{
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 11px;
    color: #0F172A;
    font-size: 14px;
    font-family: {FONT_FAMILY};
    padding: 10px 12px;
    selection-background-color: #BFDBFE;
    selection-color: #0F172A;
}}

QPushButton#InlineTranslateBtn {{
    background-color: #2563EB;
    color: #FFFFFF;
    border: none;
    border-top-left-radius: 8px;
    border-bottom-left-radius: 8px;
    border-top-right-radius: 0px;
    border-bottom-right-radius: 0px;
    font-size: 12px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 0px 12px;
}}
QPushButton#InlineTranslateBtn:hover {{
    background-color: #1D4ED8;
}}
QPushButton#InlineTranslateBtn:pressed {{
    background-color: #1E40AF;
}}
QPushButton#InlineTranslateBtn:disabled {{
    background-color: #CBD5E1;
    color: #F8FAFC;
}}

QPushButton#InlineDirectionBtn {{
    background-color: #2563EB;
    color: #FFFFFF;
    border: none;
    border-left: 1px solid rgba(255, 255, 255, 110);
    border-top-left-radius: 0px;
    border-bottom-left-radius: 0px;
    border-top-right-radius: 8px;
    border-bottom-right-radius: 8px;
    font-size: 12px;
    font-weight: 700;
    font-family: {FONT_FAMILY};
    padding: 0px;
}}
QPushButton#InlineDirectionBtn:hover {{
    background-color: #1D4ED8;
}}
QPushButton#InlineDirectionBtn:pressed {{
    background-color: #1E40AF;
}}
QPushButton#InlineDirectionBtn:disabled {{
    background-color: #CBD5E1;
    color: #F8FAFC;
    border-left: 1px solid rgba(255, 255, 255, 140);
}}

QPushButton#CopyBtn {{
    background-color: #FFFFFF;
    color: #475569;
    border: 1px solid #E2E8F0;
    border-radius: 7px;
    font-size: 11px;
    font-weight: 500;
    padding: 3px 9px;
}}
QPushButton#CopyBtn:hover {{
    background-color: #F1F5F9;
    color: #0F172A;
    border-color: #CBD5E1;
}}
QPushButton#CopyBtn:disabled {{
    color: #CBD5E1;
    background-color: #F8FAFC;
}}

QLabel#StatusHint {{
    color: #94A3B8;
    font-size: 11px;
}}

QPushButton#AnalyzePillBtn {{
    background-color: #EFF6FF;
    color: #1D4ED8;
    border: 1px solid #BFDBFE;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 4px 10px;
    text-align: left;
}}
QPushButton#AnalyzePillBtn:hover {{
    background-color: #DBEAFE;
    border-color: #93C5FD;
    color: #1E40AF;
}}
QPushButton#AnalyzePillBtn:pressed {{
    background-color: #BFDBFE;
}}

QWidget#AnalysisDrawer {{
    background-color: #F8FAFF;
    border: 1px solid #DBEAFE;
    border-radius: 10px;
    font-family: {FONT_FAMILY};
}}
QLabel#AnalysisTitle {{
    color: #1D4ED8;
    font-size: 12px;
    font-weight: 600;
}}
QLabel#AnalysisChip {{
    color: #475569;
    font-size: 11px;
}}
QPushButton#AnalysisMiniBtn {{
    background-color: #FFFFFF;
    color: #2563EB;
    border: 1px solid #DBEAFE;
    border-radius: 6px;
    font-size: 11px;
    font-weight: 500;
    padding: 2px 7px;
}}
QPushButton#AnalysisMiniBtn:hover {{
    background-color: #EFF6FF;
    border-color: #93C5FD;
}}
QPushButton#AnalysisMiniBtn:disabled {{
    color: #CBD5E1;
    border-color: #E2E8F0;
}}
QTextEdit#AnalysisOutput {{
    background-color: transparent;
    border: none;
    color: #1E293B;
    font-size: 13px;
    font-family: {FONT_FAMILY};
    selection-background-color: #BFDBFE;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px 0px;
}}
QScrollBar::handle:vertical {{
    background: #CBD5E1;
    border-radius: 3px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background: #94A3B8;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""


RESULT_CARD_QSS = f"""
QWidget#ResultCardContainer {{
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 13px;
    font-family: {FONT_FAMILY};
}}

QLabel#CardTitle {{
    color: #0F172A;
    font-size: 12px;
    font-weight: 600;
}}
QLabel#CardModeBadge {{
    color: #B45309;
    background-color: #FEF3C7;
    border: 1px solid #FDE68A;
    border-radius: 7px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 600;
}}
QLabel#CardLookupChip {{
    color: #0369A1;
    background-color: #F0F9FF;
    border: 1px solid #BAE6FD;
    border-radius: 6px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 500;
}}
QLabel#CardLookupChip[disabled_state="true"] {{
    color: #94A3B8;
    background-color: #F1F5F9;
    border: 1px solid #E2E8F0;
}}

QLabel#CardSectionLabel {{
    color: #64748B;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.3px;
}}

QTextEdit#CardSource {{
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 9px;
    color: #0F172A;
    font-size: 13.5px;
    font-family: {FONT_FAMILY};
    padding: 7px 10px;
    selection-background-color: #BFDBFE;
    selection-color: #0F172A;
}}

QTextEdit#CardOutput {{
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 9px;
    color: #0F172A;
    font-size: 14px;
    font-family: {FONT_FAMILY};
    padding: 7px 10px;
    selection-background-color: #BFDBFE;
    selection-color: #0F172A;
}}

QPushButton#CardActionBtn {{
    background-color: #F8FAFC;
    color: #475569;
    border: 1px solid #E2E8F0;
    border-radius: 6px;
    font-size: 11px;
    font-weight: 500;
    padding: 2px 8px;
}}
QPushButton#CardActionBtn:hover {{
    background-color: #EFF6FF;
    color: #1D4ED8;
    border-color: #BFDBFE;
}}

QPushButton#CardCloseBtn {{
    background-color: transparent;
    color: #94A3B8;
    border: none;
    border-radius: 6px;
    font-size: 14px;
    font-weight: 600;
}}
QPushButton#CardCloseBtn:hover {{
    background-color: #FEE2E2;
    color: #DC2626;
}}

QPushButton#CardAnalyzeBtn {{
    background-color: #EFF6FF;
    color: #1D4ED8;
    border: 1px solid #BFDBFE;
    border-radius: 6px;
    font-size: 11px;
    font-weight: 600;
    padding: 2px 8px;
}}
QPushButton#CardAnalyzeBtn:hover {{
    background-color: #DBEAFE;
    border-color: #93C5FD;
}}
QPushButton#CardAnalyzeBtn:disabled {{
    background-color: #F8FAFC;
    color: #CBD5E1;
    border-color: #E2E8F0;
}}

QPushButton#AnalyzePillBtn {{
    background-color: #EFF6FF;
    color: #1D4ED8;
    border: 1px solid #BFDBFE;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 4px 10px;
    text-align: left;
}}
QPushButton#AnalyzePillBtn:hover {{
    background-color: #DBEAFE;
    border-color: #93C5FD;
    color: #1E40AF;
}}

QWidget#AnalysisDrawer {{
    background-color: #F8FAFF;
    border: 1px solid #DBEAFE;
    border-radius: 10px;
    font-family: {FONT_FAMILY};
}}
QLabel#AnalysisTitle {{
    color: #1D4ED8;
    font-size: 12px;
    font-weight: 600;
}}
QLabel#AnalysisChip {{
    color: #475569;
    font-size: 11px;
}}
QPushButton#AnalysisMiniBtn {{
    background-color: #FFFFFF;
    color: #2563EB;
    border: 1px solid #DBEAFE;
    border-radius: 6px;
    font-size: 11px;
    font-weight: 500;
    padding: 2px 7px;
}}
QPushButton#AnalysisMiniBtn:hover {{
    background-color: #EFF6FF;
    border-color: #93C5FD;
}}
QPushButton#AnalysisMiniBtn:disabled {{
    color: #CBD5E1;
    border-color: #E2E8F0;
}}
QTextEdit#AnalysisOutput {{
    background-color: transparent;
    border: none;
    color: #1E293B;
    font-size: 13px;
    font-family: {FONT_FAMILY};
    selection-background-color: #BFDBFE;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px 0px;
}}
QScrollBar::handle:vertical {{
    background: #CBD5E1;
    border-radius: 3px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background: #94A3B8;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""


SETTINGS_QSS = f"""
QDialog {{
    background-color: #FFFFFF;
    font-family: {FONT_FAMILY};
}}
QLabel {{
    color: #1E293B;
    font-size: 13px;
    font-family: {FONT_FAMILY};
}}
QLabel#SettingsHeader {{
    color: #0F172A;
    font-size: 16px;
    font-weight: 700;
}}
QLabel#SettingsSub {{
    color: #64748B;
    font-size: 12px;
}}
QLineEdit, QSpinBox {{
    background-color: #F8FAFC;
    border: 1.5px solid #E2E8F0;
    border-radius: 8px;
    padding: 7px 10px;
    color: #0F172A;
    font-size: 13px;
    font-family: {FONT_FAMILY};
}}
QLineEdit:focus, QSpinBox:focus {{
    background-color: #FFFFFF;
    border-color: #3B82F6;
}}
QComboBox {{
    background-color: #F8FAFC;
    border: 1.5px solid #E2E8F0;
    border-radius: 8px;
    padding: 6px 28px 6px 10px;
    color: #0F172A;
    font-size: 13px;
    font-family: {FONT_FAMILY};
    min-height: 20px;
}}
QComboBox:hover {{
    border-color: #CBD5E1;
}}
QComboBox:focus, QComboBox:on {{
    background-color: #FFFFFF;
    border-color: #3B82F6;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 26px;
    border: none;
    background: transparent;
}}
QComboBox::down-arrow {{
    image: url("{_CHEVRON_DOWN_URL}");
    width: 12px;
    height: 12px;
}}
QComboBox QAbstractItemView {{
    background-color: #FFFFFF;
    color: #0F172A;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 4px;
    outline: 0px;
    selection-background-color: #EFF6FF;
    selection-color: #1D4ED8;
    font-size: 13px;
    font-family: {FONT_FAMILY};
}}
QComboBox QAbstractItemView::item {{
    min-height: 28px;
    padding: 4px 10px;
    border-radius: 5px;
    color: #0F172A;
    background-color: #FFFFFF;
}}
QComboBox QAbstractItemView::item:hover {{
    background-color: #F1F5F9;
    color: #0F172A;
}}
QComboBox QAbstractItemView::item:selected {{
    background-color: #EFF6FF;
    color: #1D4ED8;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px 0px;
}}
QScrollBar::handle:vertical {{
    background: #CBD5E1;
    border-radius: 4px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: #94A3B8;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
QCheckBox {{
    color: #1E293B;
    font-size: 13px;
    spacing: 8px;
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1.5px solid #CBD5E1;
    background-color: #FFFFFF;
}}
QCheckBox::indicator:hover {{
    border-color: #3B82F6;
}}
QCheckBox::indicator:checked {{
    border: 1.5px solid #2563EB;
    background-color: #2563EB;
    image: url("{_CHECKMARK_URL}");
}}
QCheckBox::indicator:checked:hover {{
    border-color: #1D4ED8;
    background-color: #1D4ED8;
}}
QRadioButton::indicator {{
    width: 13px;
    height: 13px;
    border-radius: 8px;
    border: 1.5px solid #CBD5E1;
    background-color: #FFFFFF;
}}
QRadioButton::indicator:hover {{
    border-color: #3B82F6;
}}
QRadioButton::indicator:checked {{
    width: 6px;
    height: 6px;
    border: 5px solid #2563EB;
    border-radius: 8px;
    background-color: #FFFFFF;
}}
QPushButton#PrimaryBtn {{
    background-color: #2563EB;
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    padding: 8px 18px;
    font-size: 13px;
    font-weight: 600;
}}
QPushButton#PrimaryBtn:hover {{
    background-color: #1D4ED8;
}}
QPushButton#SecondaryBtn {{
    background-color: #F1F5F9;
    color: #334155;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
    padding: 8px 14px;
    font-size: 13px;
    font-weight: 500;
}}
QPushButton#SecondaryBtn:hover {{
    background-color: #E2E8F0;
}}
QFrame#ModeCard {{
    background-color: #F8FAFC;
    border: 1.5px solid #E2E8F0;
    border-radius: 10px;
}}
QFrame#ModeCard[selected="true"] {{
    background-color: #F8FAFF;
    border: 1.5px solid #3B82F6;
}}
QRadioButton#ModeRadio {{
    color: #0F172A;
    font-size: 13px;
    font-weight: 600;
    spacing: 8px;
}}
QLabel#ModeSummary {{
    color: #64748B;
    font-size: 11.5px;
    padding-left: 22px;
}}
QWidget#ModeDetailBox {{
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
}}
"""


LOOKUP_POPUP_QSS = f"""
QWidget#LookupContainer {{
    background-color: #FFFFFF;
    border: 1px solid #BFDBFE;
    border-radius: 11px;
    font-family: {FONT_FAMILY};
}}
QLabel#LookupTerm {{
    color: #0F172A;
    font-size: 13px;
    font-weight: 700;
}}
QLabel#LookupBadge {{
    color: #0369A1;
    background-color: #F0F9FF;
    border: 1px solid #BAE6FD;
    border-radius: 6px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 600;
}}
QPushButton#LookupIconBtn {{
    background-color: transparent;
    border: none;
    border-radius: 5px;
}}
QPushButton#LookupIconBtn:hover {{
    background-color: #F1F5F9;
}}
QPushButton#LookupCloseBtn {{
    background-color: transparent;
    color: #94A3B8;
    border: none;
    border-radius: 5px;
    font-size: 13px;
    font-weight: 600;
}}
QPushButton#LookupCloseBtn:hover {{
    background-color: #FEE2E2;
    color: #DC2626;
}}
QTextEdit#LookupOutput {{
    background-color: transparent;
    border: none;
    color: #1E293B;
    font-size: 12.5px;
    font-family: {FONT_FAMILY};
    selection-background-color: #BFDBFE;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px 0px;
}}
QScrollBar::handle:vertical {{
    background: #CBD5E1;
    border-radius: 3px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background: #94A3B8;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""


CHAT_WINDOW_QSS = f"""
QWidget#ChatCard {{
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 14px;
    font-family: {FONT_FAMILY};
}}
QWidget#ChatCard[maximized="true"] {{
    border: none;
    border-radius: 0px;
}}

QLabel#ChatTitleLabel {{
    color: #0F172A;
    font-size: 14px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
}}
QLabel#ChatModelBadge {{
    color: #1D4ED8;
    background-color: #EFF6FF;
    border: 1px solid #BFDBFE;
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
}}
QLabel#ChatModelBadge[fallback="true"] {{
    color: #B45309;
    background-color: #FEF3C7;
    border: 1px solid #FDE68A;
}}

QPushButton#TitleIconBtn {{
    background-color: transparent;
    border: none;
    border-radius: 7px;
    color: #64748B;
    font-size: 14px;
    font-weight: 600;
}}
QPushButton#TitleIconBtn:hover {{
    background-color: #F1F5F9;
    color: #0F172A;
}}
QPushButton#TitleCloseBtn {{
    background-color: transparent;
    border: none;
    border-radius: 7px;
    color: #64748B;
    font-size: 15px;
    font-weight: 600;
}}
QPushButton#TitleCloseBtn:hover {{
    background-color: #FEE2E2;
    color: #DC2626;
}}

QLabel#WelcomeHeading {{
    color: #0F172A;
    font-size: 20px;
    font-weight: 700;
    font-family: {FONT_FAMILY};
}}
QLabel#WelcomeSub {{
    color: #64748B;
    font-size: 12.5px;
    font-family: {FONT_FAMILY};
}}
QFrame#WelcomeOptionCard {{
    background-color: #F8FAFC;
    border: 1.5px solid #E2E8F0;
    border-radius: 13px;
}}
QFrame#WelcomeOptionCard:hover {{
    background-color: #F0F7FF;
    border: 1.5px solid #3B82F6;
}}
QLabel#OptionCardTitle {{
    color: #0F172A;
    font-size: 14.5px;
    font-weight: 700;
    font-family: {FONT_FAMILY};
    background: transparent;
}}
QLabel#OptionCardDesc {{
    color: #475569;
    font-size: 12px;
    font-family: {FONT_FAMILY};
    background: transparent;
}}
QPushButton#OptionStartBtn {{
    background-color: #2563EB;
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    font-size: 12.5px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 7px 14px;
}}
QPushButton#OptionStartBtn:hover {{
    background-color: #1D4ED8;
}}
QPushButton#OptionSecondaryBtn {{
    background-color: #FFFFFF;
    color: #1D4ED8;
    border: 1.5px solid #BFDBFE;
    border-radius: 8px;
    font-size: 12.5px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 7px 14px;
}}
QPushButton#OptionSecondaryBtn:hover {{
    background-color: #EFF6FF;
    border-color: #60A5FA;
}}

QScrollArea#ChatScrollArea {{
    background-color: #F4F6FA;
    border: 1px solid #E2E8F0;
    border-radius: 11px;
}}
QWidget#ChatScrollBody {{
    background-color: #F4F6FA;
}}

QFrame#AiBubbleFrame, QFrame#UserBubbleFrame {{
    background: transparent;
    border: none;
}}
QFrame#AiBubbleInnerBox, QFrame#UserBubbleInnerBox {{
    background-color: transparent;
    border: none;
}}
QLabel#BubbleRoleAi {{
    color: #1E3A8A;
    background-color: #FFFFFF;
    border: 1px solid #93C5FD;
    border-radius: 7px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 700;
}}
QLabel#BubbleRoleUser {{
    color: #065F46;
    background-color: #FFFFFF;
    border: 1px solid #6EE7B7;
    border-radius: 7px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 700;
}}
QTextEdit#BubbleTextEdit {{
    background-color: transparent;
    border: none;
    color: #0F172A;
    font-size: 14px;
    font-family: {FONT_FAMILY};
    padding: 0px;
    selection-background-color: #BFDBFE;
    selection-color: #0F172A;
}}
QFrame#BubbleTranslationBox {{
    background-color: #F8FAFF;
    border-top: 1px dashed #C7D2FE;
    border-bottom-left-radius: 6px;
    border-bottom-right-radius: 6px;
}}
QFrame#UserBubbleFrame QFrame#BubbleTranslationBox {{
    background-color: #F4FDF8;
    border-top: 1px dashed #A7F3D0;
}}
QLabel#BubbleTranslationLabel {{
    color: #334155;
    font-size: 13px;
    font-family: {FONT_FAMILY};
    background: transparent;
}}

QPushButton#BubbleActionBtn {{
    background-color: #FFFFFF;
    color: #334155;
    border: 1px solid #CBD5E1;
    border-radius: 7px;
    font-size: 11px;
    font-weight: 500;
    font-family: {FONT_FAMILY};
    padding: 2px 9px;
}}
QFrame#AiBubbleFrame QPushButton#BubbleActionBtn {{
    background-color: #FFFFFF;
    color: #1E40AF;
    border: 1px solid #93C5FD;
}}
QFrame#AiBubbleFrame QPushButton#BubbleActionBtn:hover {{
    background-color: #EFF6FF;
    color: #1D4ED8;
    border-color: #3B82F6;
}}
QFrame#UserBubbleFrame QPushButton#BubbleActionBtn {{
    background-color: #FFFFFF;
    color: #065F46;
    border: 1px solid #6EE7B7;
}}
QFrame#UserBubbleFrame QPushButton#BubbleActionBtn:hover {{
    background-color: #ECFDF5;
    color: #047857;
    border-color: #10B981;
}}
QPushButton#BubbleActionBtn:hover {{
    background-color: #EFF6FF;
    color: #1D4ED8;
    border-color: #BFDBFE;
}}
QPushButton#BubbleActionBtn:disabled {{
    color: #94A3B8;
    background-color: rgba(255, 255, 255, 180);
    border-color: #E2E8F0;
}}
QPushButton#BubbleActionBtn[active="true"] {{
    background-color: #FFFFFF;
    color: #1D4ED8;
    border-color: #60A5FA;
}}

QFrame#ChatComposerFrame {{
    background-color: qlineargradient(
        x1: 0, y1: 0, x2: 1, y2: 1,
        stop: 0 #E2E8F0,
        stop: 0.55 #DCE7FA,
        stop: 1 #CFE0FC
    );
    border: 1px solid #B6CBEB;
    border-radius: 12px;
}}
QTextEdit#ChatInputEdit {{
    background-color: #FFFFFF;
    border: 1.5px solid #CBD5E1;
    border-radius: 9px;
    color: #0F172A;
    font-size: 13.5px;
    font-family: {FONT_FAMILY};
    padding: 8px 10px;
    selection-background-color: #BFDBFE;
    selection-color: #0F172A;
}}
QTextEdit#ChatInputEdit:focus {{
    background-color: #FFFFFF;
    border-color: #3B82F6;
}}

QPushButton#ChatSendBtn {{
    background-color: #2563EB;
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    font-size: 12.5px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 7px 15px;
}}
QPushButton#ChatSendBtn:hover {{
    background-color: #1D4ED8;
}}
QPushButton#ChatSendBtn:disabled {{
    background-color: #CBD5E1;
    color: #F8FAFC;
}}
QPushButton#ChatSendBtn[stop_mode="true"] {{
    background-color: #DC2626;
}}
QPushButton#ChatSendBtn[stop_mode="true"]:hover {{
    background-color: #B91C1C;
}}

QPushButton#DraftTranslateBtn {{
    background-color: #FFFFFF;
    color: #1D4ED8;
    border: 1px solid #BFDBFE;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 7px 11px;
}}
QPushButton#DraftTranslateBtn:hover {{
    background-color: #EFF6FF;
    border-color: #93C5FD;
}}
QPushButton#DraftTranslateBtn:disabled {{
    color: #CBD5E1;
    border-color: #E2E8F0;
    background-color: #F8FAFC;
}}
QPushButton#ChatMicBtn {{
    background-color: #FFFFFF;
    color: #047857;
    border: 1px solid #A7F3D0;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 5px 10px;
}}
QPushButton#ChatMicBtn:hover {{
    background-color: #ECFDF5;
    border-color: #6EE7B7;
}}
QPushButton#ChatMicBtn[recording="true"] {{
    background-color: #FEE2E2;
    color: #DC2626;
    border: 1px solid #FCA5A5;
}}
QPushButton#ChatMicBtn[recording="true"]:hover {{
    background-color: #FECACA;
    border-color: #F87171;
}}
QPushButton#ChatMicBtn:disabled {{
    color: #94A3B8;
    background-color: #F8FAFC;
    border-color: #E2E8F0;
}}

QPushButton#AnalyzePillBtn {{
    background-color: #EFF6FF;
    color: #1D4ED8;
    border: 1px solid #BFDBFE;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 4px 10px;
    text-align: left;
}}
QPushButton#AnalyzePillBtn:hover {{
    background-color: #DBEAFE;
    border-color: #93C5FD;
    color: #1E40AF;
}}

QWidget#AnalysisDrawer {{
    background-color: #F8FAFF;
    border: 1px solid #DBEAFE;
    border-radius: 10px;
    font-family: {FONT_FAMILY};
}}
QLabel#AnalysisTitle {{
    color: #1D4ED8;
    font-size: 12px;
    font-weight: 600;
}}
QLabel#AnalysisChip {{
    color: #475569;
    font-size: 11px;
}}
QPushButton#AnalysisMiniBtn {{
    background-color: #FFFFFF;
    color: #2563EB;
    border: 1px solid #DBEAFE;
    border-radius: 6px;
    font-size: 11px;
    font-weight: 500;
    padding: 2px 7px;
}}
QPushButton#AnalysisMiniBtn:hover {{
    background-color: #EFF6FF;
    border-color: #93C5FD;
}}
QPushButton#AnalysisMiniBtn:disabled {{
    color: #CBD5E1;
    border-color: #E2E8F0;
}}

QLabel#ChatStatusHint {{
    color: #94A3B8;
    font-size: 11px;
}}

QSplitter::handle:vertical {{
    background-color: #E2E8F0;
    height: 4px;
    border-radius: 2px;
    margin: 2px 60px;
}}
QSplitter::handle:vertical:hover {{
    background-color: #93C5FD;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px 0px;
}}
QScrollBar::handle:vertical {{
    background: #CBD5E1;
    border-radius: 3px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background: #94A3B8;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""


TRANSCRIPTION_WINDOW_QSS = f"""
QWidget#TranscribeCard {{
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 14px;
    font-family: {FONT_FAMILY};
}}
QWidget#TranscribeCard[maximized="true"] {{
    border: none;
    border-radius: 0px;
}}

QLabel#TranscribeTitle {{
    color: #0F172A;
    font-size: 14px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
}}
QLabel#TranscribeBadge {{
    color: #047857;
    background-color: #ECFDF5;
    border: 1px solid #A7F3D0;
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
}}
QLabel#TranscribeBadge[live="true"] {{
    color: #B91C1C;
    background-color: #FEF2F2;
    border: 1px solid #FECACA;
}}

QPushButton#TitleIconBtn {{
    background-color: transparent;
    border: none;
    border-radius: 7px;
    color: #64748B;
    font-size: 14px;
    font-weight: 600;
}}
QPushButton#TitleIconBtn:hover {{
    background-color: #F1F5F9;
    color: #0F172A;
}}
QPushButton#TitleCloseBtn {{
    background-color: transparent;
    border: none;
    border-radius: 7px;
    color: #64748B;
    font-size: 15px;
    font-weight: 600;
}}
QPushButton#TitleCloseBtn:hover {{
    background-color: #FEE2E2;
    color: #DC2626;
}}

QFrame#ControlBarFrame {{
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
}}
QPushButton#SourceToggleBtn {{
    background-color: #FFFFFF;
    color: #475569;
    border: 1px solid #CBD5E1;
    border-radius: 7px;
    font-size: 12px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 4px 11px;
}}
QPushButton#SourceToggleBtn:hover {{
    background-color: #F1F5F9;
    color: #0F172A;
}}
QPushButton#SourceToggleBtn[selected="true"] {{
    background-color: #EFF6FF;
    color: #1D4ED8;
    border: 1.5px solid #60A5FA;
}}

QPushButton#StartListenBtn {{
    background-color: #059669;
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 600;
    font-family: {FONT_FAMILY};
    padding: 5px 14px;
}}
QPushButton#StartListenBtn:hover {{
    background-color: #047857;
}}
QPushButton#StartListenBtn[running="true"] {{
    background-color: #DC2626;
}}
QPushButton#StartListenBtn[running="true"]:hover {{
    background-color: #B91C1C;
}}

QPushButton#ToolPillBtn {{
    background-color: #FFFFFF;
    color: #475569;
    border: 1px solid #CBD5E1;
    border-radius: 7px;
    font-size: 11.5px;
    font-weight: 500;
    font-family: {FONT_FAMILY};
    padding: 4px 9px;
}}
QPushButton#ToolPillBtn:hover {{
    background-color: #EFF6FF;
    color: #1D4ED8;
    border-color: #93C5FD;
}}
QPushButton#ToolPillBtn[active="true"] {{
    background-color: #EFF6FF;
    color: #1D4ED8;
    border-color: #60A5FA;
    font-weight: 600;
}}

QTextEdit#ContinuousTranscript {{
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 11px;
    color: #0F172A;
    font-size: 13px;
    font-family: {FONT_FAMILY};
    padding: 9px 12px;
    selection-background-color: #BFDBFE;
    selection-color: #0F172A;
}}

QLabel#TranscribeStatusHint {{
    color: #64748B;
    font-size: 11px;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px 0px;
}}
QScrollBar::handle:vertical {{
    background: #CBD5E1;
    border-radius: 3px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background: #94A3B8;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""
