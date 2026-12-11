"""OS-level mouse monitoring, non-destructive clipboard selection extraction, and global hotkeys."""

from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Optional

import keyboard
import pyperclip
from pynput import keyboard as pynput_keyboard
from pynput import mouse as pynput_mouse
from PySide6.QtCore import QObject, QThread, Signal

# Processes whose mouse drags must NEVER trigger synthetic Ctrl+C text selection capture
EXCLUDED_PROCESS_NAMES = {
    # Screenshot / snipping tools
    "screenclippinghost.exe",  # Windows 10/11 Win+Shift+S screenshot overlay
    "snippingtool.exe",        # Windows 11 Snipping Tool
    "snipaste.exe",
    "pixpin.exe",
    "sharex.exe",
    "flameshot.exe",
    "greenshot.exe",
    "lightshot.exe",
    "picpick.exe",
    "fscapture.exe",
    "qqscreenshot.exe",
    # Windows / Linux / WSL / SSH terminals (synthetic Ctrl+C clears selection or sends SIGINT ^C!)
    "cmd.exe",
    "conhost.exe",
    "powershell.exe",
    "pwsh.exe",
    "windowsterminal.exe",
    "openconsole.exe",
    "wt.exe",
    "mintty.exe",
    "wsl.exe",
    "wslhost.exe",
    "wslg.exe",
    "ubuntu.exe",
    "ubuntu1804.exe",
    "ubuntu2004.exe",
    "ubuntu2204.exe",
    "ubuntu2404.exe",
    "debian.exe",
    "kali.exe",
    "bash.exe",
    "git-bash.exe",
    "sh.exe",
    "zsh.exe",
    "conemu.exe",
    "conemu64.exe",
    "conemuc.exe",
    "conemuc64.exe",
    "cmder.exe",
    "putty.exe",
    "xshell.exe",
    "mobaxterm.exe",
    "finalshell.exe",
    "windterm.exe",
    "electerm.exe",
    "termius.exe",
    "securecrt.exe",
    "wezterm-gui.exe",
    "alacritty.exe",
    "tabby.exe",
    "hyper.exe",
    "terminus.exe",
}

# Prefix fallback for versioned WSL / Linux distro executables (e.g., ubuntu2604.exe, opensuse-*.exe)
EXCLUDED_PROCESS_PREFIXES = (
    "ubuntu",
    "wsl",
    "debian",
    "kali",
    "opensuse",
    "conemu",
)

EXCLUDED_WINDOW_CLASSES = {
    "Progman",                        # Windows Desktop icons
    "WorkerW",                        # Windows Desktop background
    "Shell_TrayWnd",                  # Primary taskbar
    "Shell_SecondaryTrayWnd",         # Secondary taskbar
    "ConsoleWindowClass",             # Classic CMD / PowerShell / Anaconda Prompt / WSL console
    "CASCADIA_HOSTING_WINDOW_CLASS",  # Windows Terminal
    "mintty",                         # Git Bash / MSYS2
}

# Win32 clipboard constants
_CF_TEXT = 1
_CF_OEMTEXT = 7
_CF_DIB = 8
_CF_UNICODETEXT = 13
_CF_HDROP = 15
_CF_DIBV5 = 17
_GMEM_MOVEABLE = 0x0002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_SAFE_STANDARD_FORMATS = {
    _CF_TEXT,
    _CF_OEMTEXT,
    _CF_DIB,
    _CF_UNICODETEXT,
    _CF_HDROP,
    _CF_DIBV5,
}

_SAFE_REGISTERED_FORMAT_NAMES = {
    "PNG",
    "JFIF",
    "GIF",
    "image/png",
    "image/jpeg",
    "HTML Format",
    "Rich Text Format",
    "Preferred DropEffect",
    "FileNameW",
    "FileName",
}

_MAX_FORMAT_BACKUP_BYTES = 32 * 1024 * 1024  # 32 MB per format safety cap


if sys.platform == "win32":
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _advapi32 = ctypes.windll.advapi32
    _shell32 = ctypes.windll.shell32

    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND

    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL

    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short

    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL

    _user32.WindowFromPoint.argtypes = [wintypes.POINT]
    _user32.WindowFromPoint.restype = wintypes.HWND

    _user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetAncestor.restype = wintypes.HWND

    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int

    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE

    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _user32.GetClipboardSequenceNumber.argtypes = []
    _user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL

    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL

    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = wintypes.BOOL

    _user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
    _user32.EnumClipboardFormats.restype = wintypes.UINT

    _user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    _user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

    _user32.GetClipboardData.argtypes = [wintypes.UINT]
    _user32.GetClipboardData.restype = wintypes.HANDLE

    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _user32.SetClipboardData.restype = wintypes.HANDLE

    _user32.GetClipboardFormatNameW.argtypes = [wintypes.UINT, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClipboardFormatNameW.restype = ctypes.c_int

    _kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalSize.restype = ctypes.c_size_t

    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p

    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL

    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL

    _kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalFree.restype = wintypes.HGLOBAL

    _advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    _advapi32.OpenProcessToken.restype = wintypes.BOOL

    _advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _advapi32.GetTokenInformation.restype = wintypes.BOOL


def is_current_process_elevated() -> bool:
    """Return True if our own process is running with Windows Administrator privileges."""
    if sys.platform != "win32":
        return False
    try:
        return bool(_shell32.IsUserAnAdmin())
    except Exception:
        return False


def is_foreground_uipi_blocked() -> tuple[bool, str]:
    """Detect whether the foreground window is Administrator-elevated while our app is non-elevated.

    Windows UIPI silently drops SendInput(Ctrl+C) from a normal process to an elevated window
    (such as VPN/TUN apps like Easytier GUI, Task Manager, or Admin consoles).
    """
    if sys.platform != "win32" or is_current_process_elevated():
        return False, ""
    try:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return False, ""
        proc_name, _ = _get_window_info(hwnd)

        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return False, ""

        # Trying PROCESS_QUERY_INFORMATION (0x0400) or OpenProcessToken(TOKEN_QUERY=0x0008)
        # on an elevated process from a non-elevated process fails with ERROR_ACCESS_DENIED (5).
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            if ctypes.get_last_error() == 5:
                return True, proc_name
            return False, ""
        try:
            token = wintypes.HANDLE()
            if not _advapi32.OpenProcessToken(handle, 0x0008, ctypes.byref(token)):
                return True, proc_name
            try:
                elevation = wintypes.DWORD(0)
                ret_len = wintypes.DWORD(0)
                # TokenElevation = 20
                if _advapi32.GetTokenInformation(
                    token, 20, ctypes.byref(elevation), ctypes.sizeof(elevation), ctypes.byref(ret_len)
                ):
                    if elevation.value != 0:
                        return True, proc_name
            finally:
                _kernel32.CloseHandle(token)
        finally:
            _kernel32.CloseHandle(handle)
        return False, ""
    except Exception:
        return False, ""


def _get_window_info(hwnd: int) -> tuple[str, str]:
    """Return (process_basename_lower, window_class_name) for a given Win32 HWND."""
    if sys.platform != "win32" or not hwnd:
        return "", ""
    try:
        cls_buf = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(hwnd, cls_buf, 256)
        cls_name = cls_buf.value

        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ""
        if pid.value:
            handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
            if handle:
                try:
                    path_buf = ctypes.create_unicode_buffer(1024)
                    size = wintypes.DWORD(1024)
                    if _kernel32.QueryFullProcessImageNameW(handle, 0, path_buf, ctypes.byref(size)):
                        proc_name = Path(path_buf.value).name.lower()
                finally:
                    _kernel32.CloseHandle(handle)
        return proc_name, cls_name
    except Exception:
        return "", ""


def _is_excluded_window_info(proc_name: str, cls_name: str) -> bool:
    if cls_name in EXCLUDED_WINDOW_CLASSES:
        return True
    if proc_name in EXCLUDED_PROCESS_NAMES:
        return True
    if proc_name and any(proc_name.startswith(prefix) for prefix in EXCLUDED_PROCESS_PREFIXES):
        return True
    return False


def get_foreground_window_info() -> tuple[str, str]:
    """Return (process_basename_lower, window_class_name) of the active foreground window on Windows."""
    if sys.platform != "win32":
        return "", ""
    try:
        return _get_window_info(_user32.GetForegroundWindow())
    except Exception:
        return "", ""


def get_foreground_window_rect() -> tuple[int, tuple[int, int, int, int]]:
    """Return (hwnd, (left, top, right, bottom)) of the active foreground window in physical pixels."""
    if sys.platform != "win32":
        return 0, (0, 0, 0, 0)
    try:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return 0, (0, 0, 0, 0)
        rect = wintypes.RECT()
        if _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return int(hwnd), (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        return int(hwnd), (0, 0, 0, 0)
    except Exception:
        return 0, (0, 0, 0, 0)


def is_modifier_key_pressed() -> bool:
    """Return True if Ctrl, Alt, or Win key is physically held down right now."""
    if sys.platform != "win32":
        return False
    try:
        # VK_CONTROL=0x11, VK_MENU(Alt)=0x12, VK_LWIN=0x5B, VK_RWIN=0x5C
        for vk in (0x11, 0x12, 0x5B, 0x5C):
            if _user32.GetAsyncKeyState(vk) & 0x8000:
                return True
        return False
    except Exception:
        return False


def is_excluded_foreground_window(check_cursor: bool = True) -> bool:
    """Return True if the foreground window (or optionally the window under cursor) is excluded."""
    if sys.platform != "win32":
        return False

    proc_name, cls_name = get_foreground_window_info()
    if _is_excluded_window_info(proc_name, cls_name):
        return True

    if check_cursor:
        # Also check the top-level window directly under the physical cursor (drags starting on unfocused terminals)
        try:
            pt = wintypes.POINT()
            if _user32.GetCursorPos(ctypes.byref(pt)):
                hit_hwnd = _user32.WindowFromPoint(pt)
                if hit_hwnd:
                    root_hwnd = _user32.GetAncestor(hit_hwnd, 2) or hit_hwnd  # GA_ROOT = 2
                    for h in (hit_hwnd, root_hwnd):
                        p_name, c_name = _get_window_info(h)
                        if _is_excluded_window_info(p_name, c_name):
                            return True
        except Exception:
            pass

    return False


def _open_clipboard_with_retry(retries: int = 6, delay: float = 0.01) -> bool:
    for _ in range(retries):
        if _user32.OpenClipboard(None):
            return True
        time.sleep(delay)
    return False


def _is_safe_hglobal_format(fmt: int) -> bool:
    if fmt in _SAFE_STANDARD_FORMATS:
        return True
    if fmt >= 0xC000:
        buf = ctypes.create_unicode_buffer(128)
        length = _user32.GetClipboardFormatNameW(fmt, buf, 128)
        if length > 0 and buf.value in _SAFE_REGISTERED_FORMAT_NAMES:
            return True
    return False


def snapshot_win32_clipboard() -> Optional[dict[int, bytes]]:
    """Read-only lossless snapshot of all safe HGLOBAL clipboard formats (text, images, files)."""
    if sys.platform != "win32":
        return None
    if not _open_clipboard_with_retry():
        return None

    saved: dict[int, bytes] = {}
    try:
        fmt = _user32.EnumClipboardFormats(0)
        while fmt:
            if _is_safe_hglobal_format(fmt):
                handle = _user32.GetClipboardData(fmt)
                if handle:
                    size = _kernel32.GlobalSize(handle)
                    if 0 < size <= _MAX_FORMAT_BACKUP_BYTES:
                        ptr = _kernel32.GlobalLock(handle)
                        if ptr:
                            try:
                                saved[fmt] = ctypes.string_at(ptr, size)
                            finally:
                                _kernel32.GlobalUnlock(handle)
            fmt = _user32.EnumClipboardFormats(fmt)
    finally:
        _user32.CloseClipboard()
    return saved


def restore_win32_clipboard(snapshot: Optional[dict[int, bytes]]) -> bool:
    """Restore a previously snapshotted multi-format Windows clipboard (including screenshots & files)."""
    if sys.platform != "win32" or snapshot is None:
        return False
    if not _open_clipboard_with_retry():
        return False

    try:
        _user32.EmptyClipboard()
        for fmt, raw_bytes in snapshot.items():
            if not raw_bytes:
                continue
            hmem = _kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(raw_bytes))
            if not hmem:
                continue
            ptr = _kernel32.GlobalLock(hmem)
            if not ptr:
                _kernel32.GlobalFree(hmem)
                continue
            try:
                ctypes.memmove(ptr, raw_bytes, len(raw_bytes))
            finally:
                _kernel32.GlobalUnlock(hmem)

            if not _user32.SetClipboardData(fmt, hmem):
                _kernel32.GlobalFree(hmem)
        return True
    finally:
        _user32.CloseClipboard()


class GlobalMouseMonitor(QObject):
    """Silently monitors global mouse press/release events via pynput.

    Signals are emitted from the pynput listener thread and delivered safely
    to Qt slots on the main GUI thread via Qt's queued connections.
    """

    mouse_pressed = Signal(int, int)
    selection_drag_released = Signal(int, int)

    def __init__(self, drag_threshold: int = 10, enabled: bool = True, parent=None) -> None:
        super().__init__(parent)
        self._drag_threshold = max(3, int(drag_threshold))
        self._enabled = enabled
        self._press_pos: Optional[tuple[int, int]] = None
        self._listener: Optional[pynput_mouse.Listener] = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)

    def set_drag_threshold(self, threshold: int) -> None:
        self._drag_threshold = max(3, int(threshold))

    def start(self) -> None:
        if self._listener is not None:
            return
        self._listener = pynput_mouse.Listener(on_click=self._on_click)
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None

    def _on_click(self, x: int, y: int, button: pynput_mouse.Button, pressed: bool) -> None:
        ix, iy = int(x), int(y)
        if pressed:
            self.mouse_pressed.emit(ix, iy)
            if button == pynput_mouse.Button.left:
                self._press_pos = (ix, iy)
            else:
                self._press_pos = None
            return

        # Button released
        if button == pynput_mouse.Button.left and self._press_pos is not None:
            px, py = self._press_pos
            self._press_pos = None
            if self._enabled:
                distance = math.hypot(ix - px, iy - py)
                if distance >= self._drag_threshold:
                    self.selection_drag_released.emit(ix, iy)


class ClipboardExtractor:
    """Extracts selected text via Ctrl+C/Cmd+C without ever clobbering screenshots or files."""

    _lock = threading.Lock()

    def __init__(self, settle_delay: float = 0.045, copy_wait: float = 0.08) -> None:
        self._settle_delay = settle_delay
        self._copy_wait = copy_wait
        self._kb_controller = pynput_keyboard.Controller()

    def _send_copy_shortcut(self) -> None:
        is_macos = sys.platform == "darwin"
        modifier = pynput_keyboard.Key.cmd if is_macos else pynput_keyboard.Key.ctrl
        # Using VK_C (0x43) on Windows guarantees Ctrl+C works even with Chinese IME active.
        c_key = pynput_keyboard.KeyCode.from_vk(0x43) if sys.platform == "win32" else "c"

        self._kb_controller.press(modifier)
        try:
            self._kb_controller.press(c_key)
            self._kb_controller.release(c_key)
        finally:
            self._kb_controller.release(modifier)

    def _capture_selection_windows(self) -> tuple[str, str]:
        """Non-destructive Windows capture triggered ONLY when the user clicks the translate capsule.

        Returns (captured_text, block_reason_message).
        """
        time.sleep(self._settle_delay)

        # Only check the foreground window (cursor is currently over our non-activating float button)
        if is_excluded_foreground_window(check_cursor=False):
            return "", ""

        # Never fight the user's physical Ctrl/Alt/Win keys
        if is_modifier_key_pressed():
            return "", ""

        # Read-only multi-format snapshot (text + CF_DIB/CF_DIBV5/PNG images + CF_HDROP files)
        snapshot = snapshot_win32_clipboard()
        seq_before = _user32.GetClipboardSequenceNumber()

        # Do NOT call pyperclip.copy("") here: if Ctrl+C copies nothing, clipboard stays untouched!
        self._send_copy_shortcut()

        # Adaptive polling (every 15ms up to 260ms): fast apps finish in ~20ms, WebView2/Electron modals up to 260ms
        max_wait = max(self._copy_wait, 0.26)
        deadline = time.monotonic() + max_wait
        seq_after = seq_before
        while time.monotonic() < deadline:
            time.sleep(0.015)
            seq_after = _user32.GetClipboardSequenceNumber()
            if seq_after != seq_before:
                break

        if seq_after == seq_before:
            # Check whether Windows UIPI blocked Ctrl+C because the target window runs as Administrator
            blocked, proc_name = is_foreground_uipi_blocked()
            if blocked:
                app_label = proc_name or "当前目标窗口"
                return "", (
                    f"无法向管理员权限窗口（{app_label}）自动取词。\n\n"
                    "原因：受 Windows 安全隔离（UIPI）限制，普通权限程序无法向管理员权限窗口发送 Ctrl+C。\n"
                    "解决方法：\n"
                    "1. 在该窗口内手动按 Ctrl+C 复制，再按 Alt+Space 粘贴翻译；\n"
                    "2. 或右键「地道美语翻译.lnk」→「以管理员身份运行」即可直接划词翻译。"
                )
            return "", ""

        # If another app placed an image/non-text item on the clipboard, NEVER overwrite it!
        if not _user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
            return "", ""

        captured_text = ""
        try:
            raw_text = pyperclip.paste()
            if isinstance(raw_text, str):
                captured_text = raw_text.strip()
        except Exception:
            captured_text = ""
        finally:
            # Only restore snapshot if the user did not concurrently copy something else
            if (
                snapshot is not None
                and not is_modifier_key_pressed()
                and _user32.GetClipboardSequenceNumber() == seq_after
            ):
                restore_win32_clipboard(snapshot)

        return captured_text, ""

    def capture_selection_with_reason(self) -> tuple[str, str]:
        """Backup clipboard -> send Ctrl+C/Cmd+C -> poll -> read -> restore clipboard."""
        with self._lock:
            if sys.platform == "win32":
                return self._capture_selection_windows()

            # macOS / Linux fallback
            time.sleep(self._settle_delay)

            old_clipboard: Optional[str] = None
            try:
                old_clipboard = pyperclip.paste()
            except Exception:
                old_clipboard = None

            captured_text = ""
            try:
                try:
                    pyperclip.copy("")
                except Exception:
                    pass

                self._send_copy_shortcut()
                time.sleep(self._copy_wait)

                try:
                    raw_text = pyperclip.paste()
                    if isinstance(raw_text, str):
                        captured_text = raw_text.strip()
                except Exception:
                    captured_text = ""
            finally:
                if old_clipboard is not None:
                    try:
                        pyperclip.copy(old_clipboard)
                    except Exception:
                        pass

            return captured_text, ""

    def capture_selection(self) -> str:
        text, _ = self.capture_selection_with_reason()
        return text


class SelectionCaptureWorker(QThread):
    """Runs clipboard text extraction off the UI and OS hook threads."""

    text_captured = Signal(int, str)
    capture_blocked = Signal(int, str)

    def __init__(self, request_id: int, extractor: ClipboardExtractor, parent=None) -> None:
        super().__init__(parent)
        self._request_id = request_id
        self._extractor = extractor

    def run(self) -> None:
        text, reason = self._extractor.capture_selection_with_reason()
        if reason:
            self.capture_blocked.emit(self._request_id, reason)
        else:
            self.text_captured.emit(self._request_id, text)


class GlobalHotkeyManager(QObject):
    """Registers and manages the system-wide toggle hotkey using the keyboard library."""

    hotkey_triggered = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._handle = None
        self._current_hotkey: str = ""

    @property
    def current_hotkey(self) -> str:
        return self._current_hotkey

    def register(self, hotkey: str) -> tuple[bool, str]:
        """Register or replace the active global hotkey."""
        cleaned = hotkey.strip().lower()
        if not cleaned:
            return False, "快捷键不能为空。"

        self.unregister()
        try:
            self._handle = keyboard.add_hotkey(
                cleaned,
                self._on_hotkey,
                suppress=False,
                trigger_on_release=False,
            )
            self._current_hotkey = cleaned
            return True, ""
        except Exception as exc:
            self._handle = None
            self._current_hotkey = ""
            return False, f"全局快捷键 '{cleaned}' 注册失败：{exc}"

    def unregister(self) -> None:
        if self._handle is not None:
            try:
                keyboard.remove_hotkey(self._handle)
            except Exception:
                pass
            self._handle = None
            self._current_hotkey = ""

    def _on_hotkey(self) -> None:
        self.hotkey_triggered.emit()
