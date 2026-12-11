"""Non-focus-stealing floating translate button with expandable '>' direction selector (中译英 / 英译中)."""

from __future__ import annotations

import sys
from ctypes import wintypes

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from app.ui.icons import create_translate_badge_icon
from app.ui.styles import FONT_FAMILY, apply_drop_shadow, apply_win32_no_activate, clamp_point_to_screen


class FloatTranslateButton(QWidget):
    """Floating capsule [ 译 | > ] that expands right to [ 中译英 | 英译中 ] without stealing focus."""

    # Emits "auto" | "zh_to_en" | "en_to_zh"
    translate_requested = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._expanded = False

        # CRITICAL: Frameless + Always on top + Tool + Does not accept focus
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(6)

        # Primary split capsule: [ 译 | > ]
        self._capsule = QWidget(self)
        self._capsule.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        capsule_layout = QHBoxLayout(self._capsule)
        capsule_layout.setContentsMargins(0, 0, 0, 0)
        capsule_layout.setSpacing(0)

        self._button = QPushButton(self._capsule)
        self._button.setFixedSize(34, 34)
        self._button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._button.setToolTip("自动识别方向翻译")
        self._button.setIcon(create_translate_badge_icon(20))
        self._button.setIconSize(QSize(20, 20))
        self._button.setStyleSheet(
            """
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 #3B82F6, stop:1 #2563EB
                );
                border: 1.5px solid #FFFFFF;
                border-right: none;
                border-top-left-radius: 17px;
                border-bottom-left-radius: 17px;
                border-top-right-radius: 0px;
                border-bottom-right-radius: 0px;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 #2563EB, stop:1 #1D4ED8
                );
            }
            QPushButton:pressed {
                background-color: #1E3A8A;
            }
            """
        )
        self._button.clicked.connect(lambda: self._trigger("auto"))
        capsule_layout.addWidget(self._button)

        self._expand_btn = QPushButton(">", self._capsule)
        self._expand_btn.setFixedSize(22, 34)
        self._expand_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._expand_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._expand_btn.setToolTip("选择翻译方向（中译英 / 英译中）")
        self._expand_btn.setStyleSheet(
            f"""
            QPushButton {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 #2563EB, stop:1 #1D4ED8
                );
                color: #FFFFFF;
                font-family: {FONT_FAMILY};
                font-size: 12px;
                font-weight: 700;
                border: 1.5px solid #FFFFFF;
                border-left: 1px solid rgba(255, 255, 255, 110);
                border-top-left-radius: 0px;
                border-bottom-left-radius: 0px;
                border-top-right-radius: 17px;
                border-bottom-right-radius: 17px;
                padding-right: 2px;
            }}
            QPushButton:hover {{
                background-color: #1D4ED8;
            }}
            QPushButton:pressed {{
                background-color: #1E3A8A;
            }}
            """
        )
        self._expand_btn.clicked.connect(self._toggle_options)
        capsule_layout.addWidget(self._expand_btn)

        apply_drop_shadow(self._capsule, blur_radius=14, offset_y=3, alpha=70)
        outer.addWidget(self._capsule, 0, Qt.AlignmentFlag.AlignTop)

        # Expandable right-side vertical direction picker:
        # ┌────────┐
        # │ 中译英 │
        # │ 英译中 │
        # └────────┘
        self._options_box = QWidget(self)
        self._options_box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._options_box.setObjectName("FloatDirBox")
        self._options_box.setStyleSheet(
            f"""
            QWidget#FloatDirBox {{
                background-color: #FFFFFF;
                border: 1px solid #CBD5E1;
                border-radius: 10px;
            }}
            QPushButton {{
                background-color: transparent;
                color: #0F172A;
                border: none;
                border-radius: 6px;
                font-family: {FONT_FAMILY};
                font-size: 12px;
                font-weight: 600;
                padding: 4px 12px;
            }}
            QPushButton:hover {{
                background-color: #EFF6FF;
                color: #1D4ED8;
            }}
            QPushButton:pressed {{
                background-color: #DBEAFE;
                color: #1E40AF;
            }}
            """
        )
        opt_layout = QVBoxLayout(self._options_box)
        opt_layout.setContentsMargins(4, 4, 4, 4)
        opt_layout.setSpacing(2)

        self._zh_to_en_btn = QPushButton("中译英", self._options_box)
        self._zh_to_en_btn.setFixedHeight(26)
        self._zh_to_en_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._zh_to_en_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._zh_to_en_btn.clicked.connect(lambda: self._trigger("zh_to_en"))
        opt_layout.addWidget(self._zh_to_en_btn)

        self._en_to_zh_btn = QPushButton("英译中", self._options_box)
        self._en_to_zh_btn.setFixedHeight(26)
        self._en_to_zh_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._en_to_zh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._en_to_zh_btn.clicked.connect(lambda: self._trigger("en_to_zh"))
        opt_layout.addWidget(self._en_to_zh_btn)

        apply_drop_shadow(self._options_box, blur_radius=14, offset_y=3, alpha=55)
        self._options_box.hide()
        outer.addWidget(self._options_box, 0, Qt.AlignmentFlag.AlignTop)

        self.adjustSize()

        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.setInterval(4500)
        self._auto_hide_timer.timeout.connect(self.dismiss)

    @property
    def is_expanded(self) -> bool:
        return self._expanded

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_win32_no_activate(self)

    def nativeEvent(self, eventType, message):  # noqa: N802
        """Return MA_NOACTIVATE on WM_MOUSEACTIVATE so clicking never steals focus from WebView2/modals."""
        if sys.platform == "win32" and eventType in (b"windows_generic_MSG", "windows_generic_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == 0x0021:  # WM_MOUSEACTIVATE
                    return True, 3  # MA_NOACTIVATE
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def enterEvent(self, event) -> None:
        self._auto_hide_timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self.isVisible():
            self._auto_hide_timer.start()
        super().leaveEvent(event)

    def _set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self._options_box.setVisible(expanded)
        self._expand_btn.setText("<" if expanded else ">")
        self.adjustSize()
        if self.isVisible():
            clamped = clamp_point_to_screen(self.pos(), self.size(), margin=8)
            self.move(clamped)
            apply_win32_no_activate(self)

    def _toggle_options(self) -> None:
        self._auto_hide_timer.stop()
        self._set_expanded(not self._expanded)

    def show_near_cursor(self, cursor_pos: QPoint) -> None:
        """Popup collapsed right below-right of the mouse release point without taking focus."""
        self._set_expanded(False)
        desired = QPoint(cursor_pos.x() + 10, cursor_pos.y() + 12)
        target = clamp_point_to_screen(desired, self.size(), margin=8)
        self.move(target)
        self.show()
        self.raise_()
        apply_win32_no_activate(self)
        self._auto_hide_timer.start()

    def dismiss(self) -> None:
        self._auto_hide_timer.stop()
        self._set_expanded(False)
        if self.isVisible():
            self.hide()

    def _trigger(self, direction: str) -> None:
        self._auto_hide_timer.stop()
        self._set_expanded(False)
        self.hide()
        self.translate_requested.emit(direction)
