"""KeyCleanLock_Miya-v1.0.0

キーボード掃除中に誤ってキー入力が行われるのを防ぐ Windows 向けデスクトップアプリ。
Windows 低レベルキーボードフック (WH_KEYBOARD_LL) によりシステム全体のキー入力を
安全にブロックし、マウス操作（クリック／ダブルクリック／長押し）および自動解除タイマーで
確実に復帰できる。
"""

from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
from collections import deque
from dataclasses import dataclass
import math
from pathlib import Path
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Optional

if sys.platform == "win32":
    import winsound
else:
    winsound = None


# =============================================================================
# アプリケーション定数・ライトモード固定テーマ
# =============================================================================

APP_NAME = "KeyCleanLock_Miya-v1.0.0"
APP_TITLE = "KeyCleanLock_Miya-v1.0.0"
APP_VERSION = "v1.0.0"
SINGLE_INSTANCE_MUTEX = "Local\\KeyCleanLock_Miya_SingleInstance_Mutex"

HOLD_UNLOCK_SECONDS = 1.5
MAX_RECENT_KEYS = 8

UNLOCK_MODE_SINGLE = "single"
UNLOCK_MODE_DOUBLE = "double"
UNLOCK_MODE_HOLD = "hold"

AUTO_UNLOCK_PRESETS: list[tuple[str, int]] = [
    ("なし（手動解除のみ）", 0),
    ("1分後に自動解除", 60),
    ("3分後に自動解除", 180),
    ("5分後に自動解除（推奨）", 300),
    ("10分後に自動解除", 600),
]


class Theme:
    """システムがダークモードでも常にライトモードを維持する固定配色パレット。"""

    BG_APP = "#F4F7FB"
    BG_CARD = "#FFFFFF"
    BG_SUBTLE = "#F8FAFC"
    BORDER_CARD = "#DCE3EE"
    BORDER_STRONG = "#CBD5E1"

    TEXT_PRIMARY = "#0F172A"
    TEXT_SECONDARY = "#334155"
    TEXT_MUTED = "#64748B"

    # 待機中（ブルー系）
    IDLE_BG = "#EFF6FF"
    IDLE_BORDER = "#BFDBFE"
    IDLE_TEXT = "#1E40AF"
    IDLE_ACCENT = "#2563EB"
    IDLE_HOVER = "#1D4ED8"
    IDLE_PRESSED = "#1E3A8A"

    # ロック中（安心感のあるティール／グリーン系）
    LOCKED_BG = "#ECFDF5"
    LOCKED_BORDER = "#6EE7B7"
    LOCKED_TEXT = "#065F46"
    LOCKED_ACCENT = "#059669"
    LOCKED_TRACK = "#D1FAE5"

    # ロック解除ボタン（視認性の高いレッド系）
    UNLOCK_BG = "#DC2626"
    UNLOCK_HOVER = "#B91C1C"
    UNLOCK_PRESSED = "#991B1B"
    UNLOCK_PROGRESS = "#7F1D1D"

    # 補助ボタン・バッジ
    BTN_SEC_BG = "#FFFFFF"
    BTN_SEC_HOVER = "#F1F5F9"
    CHIP_BG = "#F1F5F9"
    CHIP_BORDER = "#CBD5E1"
    CHIP_LATEST_BG = "#DBEAFE"
    CHIP_LATEST_BORDER = "#93C5FD"
    CHIP_LATEST_TEXT = "#1E40AF"

    # 注意バナー（淡いアンバー系）
    WARN_BG = "#FFFBEB"
    WARN_BORDER = "#FDE68A"
    WARN_TEXT = "#92400E"

    FONT_FAMILY = "Yu Gothic UI"


# =============================================================================
# Windows API 定義・プラットフォーム連携ユーティリティ
# =============================================================================

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY = 19
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t


class KBDLLHOOKSTRUCT(ctypes.Structure):
    """Win32 低レベルキーボードフック構造体。"""

    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


LowLevelKeyboardProc = ctypes.WINFUNCTYPE(
    LRESULT,
    ctypes.c_int,
    wintypes.WPARAM,
    wintypes.LPARAM,
)


def _setup_win32_apis():
    """64bit Windows 11 で安全に呼び出せるよう argtypes / restype を厳密に設定する。"""
    if sys.platform != "win32":
        return None, None, None

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    dwmapi = None
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    except OSError:
        dwmapi = None

    user32.SetWindowsHookExW.argtypes = [
        ctypes.c_int,
        LowLevelKeyboardProc,
        wintypes.HINSTANCE,
        wintypes.DWORD,
    ]
    user32.SetWindowsHookExW.restype = wintypes.HHOOK

    user32.CallNextHookEx.argtypes = [
        wintypes.HHOOK,
        ctypes.c_int,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.CallNextHookEx.restype = LRESULT

    user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    user32.UnhookWindowsHookEx.restype = wintypes.BOOL

    user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.GetMessageW.restype = wintypes.BOOL

    user32.PeekMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.PeekMessageW.restype = wintypes.BOOL

    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL

    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT

    user32.PostThreadMessageW.argtypes = [
        wintypes.DWORD,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostThreadMessageW.restype = wintypes.BOOL

    user32.GetKeyNameTextW.argtypes = [
        wintypes.LONG,
        wintypes.LPWSTR,
        ctypes.c_int,
    ]
    user32.GetKeyNameTextW.restype = ctypes.c_int

    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND

    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND

    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL

    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    kernel32.CreateMutexW.argtypes = [
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    kernel32.CreateMutexW.restype = wintypes.HANDLE

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    if dwmapi is not None:
        dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

    return user32, kernel32, dwmapi


USER32, KERNEL32, DWMAPI = _setup_win32_apis()


# 主要な仮想キーコードの分かりやすい表示名テーブル（日本語 JIS キーボード対応）
VK_NAME_MAP: dict[int, str] = {
    0x08: "Backspace",
    0x09: "Tab",
    0x0C: "Clear",
    0x0D: "Enter",
    0x10: "Shift",
    0x11: "Ctrl",
    0x12: "Alt",
    0x13: "Pause",
    0x14: "CapsLock",
    0x15: "かな",
    0x19: "漢字",
    0x1B: "Esc",
    0x1C: "変換",
    0x1D: "無変換",
    0x20: "Space",
    0x21: "PageUp",
    0x22: "PageDown",
    0x23: "End",
    0x24: "Home",
    0x25: "←",
    0x26: "↑",
    0x27: "→",
    0x28: "↓",
    0x2C: "PrintScreen",
    0x2D: "Insert",
    0x2E: "Delete",
    0x5B: "左Win",
    0x5C: "右Win",
    0x5D: "Menu",
    0x5F: "Sleep",
    0x6A: "テンキー *",
    0x6B: "テンキー +",
    0x6D: "テンキー -",
    0x6E: "テンキー .",
    0x6F: "テンキー /",
    0x90: "NumLock",
    0x91: "ScrollLock",
    0xA0: "左Shift",
    0xA1: "右Shift",
    0xA2: "左Ctrl",
    0xA3: "右Ctrl",
    0xA4: "左Alt",
    0xA5: "右Alt",
    0xA6: "戻る",
    0xA7: "進む",
    0xA8: "更新",
    0xAD: "ミュート",
    0xAE: "音量ダウン",
    0xAF: "音量アップ",
    0xB0: "次の曲",
    0xB1: "前の曲",
    0xB2: "停止",
    0xB3: "再生/一時停止",
    0xBA: ":",
    0xBB: ";",
    0xBC: ",",
    0xBD: "-",
    0xBE: ".",
    0xBF: "/",
    0xC0: "@",
    0xDB: "[",
    0xDC: "\\",
    0xDD: "]",
    0xDE: "^",
    0xE2: "_",
    0xF0: "英数",
    0xF2: "ひらがな",
    0xF3: "半角/全角",
    0xF4: "半角/全角",
}


def get_key_display_name(vk_code: int, scan_code: int = 0, flags: int = 0) -> str:
    """仮想キーコードとスキャンコードから人間が読みやすいキー名を返す。"""
    if vk_code in VK_NAME_MAP:
        return VK_NAME_MAP[vk_code]
    if 0x30 <= vk_code <= 0x39:
        return chr(vk_code)
    if 0x41 <= vk_code <= 0x5A:
        return chr(vk_code)
    if 0x60 <= vk_code <= 0x69:
        return f"テンキー {vk_code - 0x60}"
    if 0x70 <= vk_code <= 0x87:
        return f"F{vk_code - 0x6F}"

    if USER32 is not None and scan_code:
        is_extended = 1 if (flags & 0x01) else 0
        lparam = (scan_code << 16) | (is_extended << 24)
        buf = ctypes.create_unicode_buffer(64)
        length = USER32.GetKeyNameTextW(lparam, buf, len(buf))
        if length > 0 and buf.value.strip():
            return buf.value.strip()

    return f"Key(0x{vk_code:02X})"


def get_resource_path(relative_path: str) -> Path:
    """通常実行および PyInstaller (--onefile) 実行の両方で同梱リソースを解決する。"""
    base_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base_dir / relative_path


def enable_dpi_awareness() -> None:
    """Windows 11 高DPI環境で文字や図形がぼやけないように DPI Awareness を有効化する。"""
    if sys.platform != "win32" or USER32 is None:
        return
    try:
        set_ctx = USER32.SetProcessDpiAwarenessContext
        set_ctx.argtypes = [ctypes.c_void_p]
        set_ctx.restype = wintypes.BOOL
        if set_ctx(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return
    except (AttributeError, OSError):
        pass

    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


def force_light_titlebar(window: tk.Misc) -> None:
    """Windows 11 がダークモード設定でもタイトルバーを常にライトモードに固定する。"""
    if sys.platform != "win32" or USER32 is None or DWMAPI is None:
        return
    try:
        window.update_idletasks()
        hwnd = USER32.GetParent(window.winfo_id())
        if not hwnd:
            hwnd = window.winfo_id()
        disable_dark = ctypes.c_int(0)
        for attr in (
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY,
        ):
            DWMAPI.DwmSetWindowAttribute(
                hwnd,
                attr,
                ctypes.byref(disable_dark),
                ctypes.sizeof(disable_dark),
            )
    except (AttributeError, OSError, tk.TclError):
        pass


def play_feedback_sound(kind: str) -> None:
    """Windows 標準の控えめな通知音を鳴らす。"""
    if winsound is None:
        return
    try:
        if kind == "lock":
            winsound.MessageBeep(winsound.MB_OK)
        elif kind == "unlock":
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except RuntimeError:
        pass


class SingleInstanceGuard:
    """Named Mutex を使って多重起動（二重ロックによる混乱）を防止する。"""

    def __init__(self, mutex_name: str) -> None:
        self._mutex_name = mutex_name
        self._handle: Optional[int] = None

    def acquire(self) -> bool:
        if sys.platform != "win32" or KERNEL32 is None:
            return True
        ctypes.set_last_error(0)
        handle = KERNEL32.CreateMutexW(None, False, self._mutex_name)
        last_error = ctypes.get_last_error()
        if not handle:
            return True
        if last_error == ERROR_ALREADY_EXISTS:
            KERNEL32.CloseHandle(handle)
            return False
        self._handle = handle
        atexit.register(self.release)
        return True

    def release(self) -> None:
        if self._handle and KERNEL32 is not None:
            try:
                KERNEL32.CloseHandle(self._handle)
            except OSError:
                pass
            self._handle = None

    @staticmethod
    def focus_existing_window(titles: tuple[str, ...]) -> None:
        if sys.platform != "win32" or USER32 is None:
            return
        try:
            for title in titles:
                hwnd = USER32.FindWindowW(None, title)
                if hwnd:
                    USER32.ShowWindow(hwnd, SW_RESTORE)
                    USER32.SetForegroundWindow(hwnd)
                    return
        except OSError:
            pass


# =============================================================================
# 低レベルキーボードフックエンジン
# =============================================================================


@dataclass(frozen=True)
class BlockedKeyEvent:
    """ブロックされたキー押下イベント。"""

    vk_code: int
    scan_code: int
    flags: int
    timestamp: float

    @property
    def display_name(self) -> str:
        return get_key_display_name(self.vk_code, self.scan_code, self.flags)


class KeyboardBlocker:
    """専用スレッド上で WH_KEYBOARD_LL を実行し、システム全体のキーボード入力を遮断する。

    特徴:
    - コールバック内では GUI 操作を一切行わず、軽量なスレッドセーフキューへの追加のみを行い
      即座に 1 を返すため、Windows の LowLevelHooksTimeout を引き起こさない。
    - 停止時はまず遮断フラグを False にしてキー入力を即座に通し、WM_QUIT 送信後に
      UnhookWindowsHookEx を確実に実行してフックを解放する。
    """

    def __init__(self) -> None:
        self._state_lock = threading.Lock()
        self._blocking = False
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._hook_handle: Optional[int] = None
        self._hook_proc = None  # GC 防止のため参照を保持
        self._ready_event = threading.Event()
        self._start_error: Optional[str] = None
        self._event_queue: queue.SimpleQueue[BlockedKeyEvent] = queue.SimpleQueue()
        atexit.register(self.stop)

    @property
    def is_active(self) -> bool:
        return self._blocking

    def start(self) -> tuple[bool, str]:
        """キーボード入力のブロックを開始する。"""
        if sys.platform != "win32" or USER32 is None or KERNEL32 is None:
            return False, "この機能は Windows 環境でのみ利用できます。"

        with self._state_lock:
            if self._blocking and self._thread is not None and self._thread.is_alive():
                return True, ""

            self._ready_event.clear()
            self._start_error = None
            self._drain_internal_queue()

            self._blocking = True
            self._thread = threading.Thread(
                target=self._hook_thread_main,
                name="KeyCleanLock-HookThread",
                daemon=True,
            )
            self._thread.start()

        if not self._ready_event.wait(timeout=3.0):
            self.stop()
            return False, "キーボードフックの初期化がタイムアウトしました。"

        if self._start_error:
            error_message = self._start_error
            self.stop()
            return False, error_message

        return True, ""

    def stop(self) -> None:
        """キーボード入力のブロックを停止し、OS フックを確実に解放する。"""
        with self._state_lock:
            self._blocking = False
            thread = self._thread
            thread_id = self._thread_id

        if thread_id and USER32 is not None:
            try:
                USER32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)
            except OSError:
                pass

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

        with self._state_lock:
            self._thread = None
            self._thread_id = None
            self._hook_handle = None
            self._hook_proc = None

    def drain_events(self, limit: int = 200) -> list[BlockedKeyEvent]:
        """キューに溜まったブロック済みキーイベントを GUI スレッドからまとめて取り出す。"""
        events: list[BlockedKeyEvent] = []
        for _ in range(limit):
            try:
                events.append(self._event_queue.get_nowait())
            except queue.Empty:
                break
        return events

    def _drain_internal_queue(self) -> None:
        while True:
            try:
                self._event_queue.get_nowait()
            except queue.Empty:
                break

    def _hook_thread_main(self) -> None:
        hook_handle = None
        try:
            self._thread_id = int(KERNEL32.GetCurrentThreadId())

            # PostThreadMessageW が確実に届くよう、先にメッセージキューを生成する
            msg = wintypes.MSG()
            USER32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)

            @LowLevelKeyboardProc
            def _low_level_keyboard_proc(
                n_code: int, w_param: int, l_param: int
            ) -> int:
                try:
                    if n_code >= 0 and self._blocking:
                        if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN) and l_param:
                            kb_struct = ctypes.cast(
                                ctypes.c_void_p(l_param),
                                ctypes.POINTER(KBDLLHOOKSTRUCT),
                            ).contents
                            self._event_queue.put_nowait(
                                BlockedKeyEvent(
                                    vk_code=int(kb_struct.vkCode),
                                    scan_code=int(kb_struct.scanCode),
                                    flags=int(kb_struct.flags),
                                    timestamp=time.monotonic(),
                                )
                            )
                        # すべてのキーイベント (KEYDOWN / KEYUP / SYSKEYDOWN / SYSKEYUP) を遮断
                        return 1
                except Exception:
                    if self._blocking:
                        return 1
                return USER32.CallNextHookEx(hook_handle, n_code, w_param, l_param)

            self._hook_proc = _low_level_keyboard_proc

            ctypes.set_last_error(0)
            hook_handle = USER32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._hook_proc, None, 0
            )
            if not hook_handle:
                h_mod = KERNEL32.GetModuleHandleW(None)
                ctypes.set_last_error(0)
                hook_handle = USER32.SetWindowsHookExW(
                    WH_KEYBOARD_LL, self._hook_proc, h_mod, 0
                )

            if not hook_handle:
                err_code = ctypes.get_last_error()
                self._start_error = (
                    f"キーボードフックの登録に失敗しました (Windows エラーコード: {err_code})。"
                )
                self._blocking = False
                self._ready_event.set()
                return

            self._hook_handle = hook_handle
            self._ready_event.set()

            while True:
                res = USER32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res == 0 or res == -1:
                    break
                USER32.TranslateMessage(ctypes.byref(msg))
                USER32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            self._start_error = f"キーボードフック処理でエラーが発生しました: {exc}"
            self._blocking = False
            self._ready_event.set()
        finally:
            if hook_handle and USER32 is not None:
                try:
                    USER32.UnhookWindowsHookEx(hook_handle)
                except OSError:
                    pass
            self._hook_handle = None
            self._blocking = False


# =============================================================================
# カスタム UI ウィジェット（角丸ボタン・ステータスアイコン・進捗バー）
# =============================================================================


def build_rounded_rect_points(
    x1: float, y1: float, x2: float, y2: float, radius: float, steps: int = 8
) -> list[float]:
    """継ぎ目のない滑らかな角丸矩形ポリゴン頂点列を生成する。"""
    r = max(0.0, min(radius, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    if r <= 0.0:
        return [x1, y1, x2, y1, x2, y2, x1, y2]

    points: list[float] = []
    corners = [
        (x2 - r, y1 + r, -math.pi / 2.0, 0.0),
        (x2 - r, y2 - r, 0.0, math.pi / 2.0),
        (x1 + r, y2 - r, math.pi / 2.0, math.pi),
        (x1 + r, y1 + r, math.pi, 1.5 * math.pi),
    ]
    for cx, cy, start_ang, end_ang in corners:
        for i in range(steps + 1):
            ang = start_ang + (end_ang - start_ang) * (i / steps)
            points.append(cx + r * math.cos(ang))
            points.append(cy + r * math.sin(ang))
    return points


class InteractiveActionButton(tk.Canvas):
    """シングルクリック・ダブルクリック・長押し進捗バーに対応した角丸アクションボタン。

    takefocus=0 に設定することで、キーボードフォーカスによる誤作動を構造的に排除する。
    """

    def __init__(
        self,
        parent: tk.Misc,
        height: int = 62,
        radius: int = 12,
        compact: bool = False,
        on_trigger: Optional[Callable[[], None]] = None,
        on_hint: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(
            parent,
            height=height,
            bg=parent.cget("bg"),
            highlightthickness=0,
            bd=0,
            cursor="hand2",
            takefocus=0,
        )
        self._radius = radius
        self._compact = compact
        self._on_trigger = on_trigger
        self._on_hint = on_hint

        self._mode = "single"  # "single" | "double" | "hold"
        self._hold_seconds = HOLD_UNLOCK_SECONDS
        self._title = ""
        self._subtitle = ""
        self._color_normal = Theme.IDLE_ACCENT
        self._color_hover = Theme.IDLE_HOVER
        self._color_pressed = Theme.IDLE_PRESSED
        self._color_progress = Theme.UNLOCK_PROGRESS

        self._hovered = False
        self._pressed = False
        self._ignore_next_release = False
        self._hold_progress = 0.0
        self._hold_start_time: Optional[float] = None
        self._hold_after_id: Optional[str] = None
        self._hold_triggered = False

        self.bind("<Configure>", lambda _e: self._redraw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Double-Button-1>", self._on_double_click)

    def configure_appearance(
        self,
        *,
        title: str,
        subtitle: str = "",
        mode: str = "single",
        color_normal: str,
        color_hover: str,
        color_pressed: str,
        color_progress: str = Theme.UNLOCK_PROGRESS,
        hold_seconds: float = HOLD_UNLOCK_SECONDS,
    ) -> None:
        self._cancel_hold()
        self._title = title
        self._subtitle = subtitle
        self._mode = mode
        self._color_normal = color_normal
        self._color_hover = color_hover
        self._color_pressed = color_pressed
        self._color_progress = color_progress
        self._hold_seconds = hold_seconds
        self._pressed = False
        self._redraw()

    def _on_enter(self, _event: tk.Event) -> None:
        self._hovered = True
        self._redraw()

    def _on_leave(self, _event: tk.Event) -> None:
        self._hovered = False
        self._pressed = False
        self._cancel_hold()
        self._redraw()

    def _on_press(self, _event: tk.Event) -> None:
        self._pressed = True
        self._ignore_next_release = False
        self._hold_triggered = False
        if self._mode == "hold":
            self._start_hold()
        self._redraw()

    def _on_release(self, event: tk.Event) -> None:
        if self._ignore_next_release:
            self._ignore_next_release = False
            self._pressed = False
            self._redraw()
            return

        was_pressed = self._pressed
        self._pressed = False

        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()

        if self._mode == "hold":
            if not self._hold_triggered and self._hold_progress > 0.0 and self._on_hint:
                self._on_hint("解除ボタンをそのまま 1.5 秒間押し続けてください。")
            self._cancel_hold()
            self._redraw()
            return

        self._redraw()

        if not (was_pressed and inside):
            return

        if self._mode == "single":
            if self._on_trigger:
                self._on_trigger()
        elif self._mode == "double":
            if self._on_hint:
                self._on_hint("解除するにはボタンを素早く2回クリック（ダブルクリック）してください。")

    def _on_double_click(self, _event: tk.Event) -> None:
        if self._mode == "double" and self._on_trigger:
            self._pressed = False
            self._ignore_next_release = True
            self._redraw()
            self._on_trigger()

    def _start_hold(self) -> None:
        self._cancel_hold()
        self._hold_start_time = time.monotonic()
        self._hold_progress = 0.0
        self._tick_hold()

    def _tick_hold(self) -> None:
        if not self._pressed or self._hold_start_time is None:
            return
        elapsed = time.monotonic() - self._hold_start_time
        ratio = min(1.0, elapsed / max(0.1, self._hold_seconds))
        self._hold_progress = ratio
        self._redraw()

        if ratio >= 1.0:
            self._hold_triggered = True
            self._pressed = False
            self._ignore_next_release = True
            self._cancel_hold()
            self._redraw()
            if self._on_trigger:
                self._on_trigger()
            return

        self._hold_after_id = self.after(16, self._tick_hold)

    def _cancel_hold(self) -> None:
        if self._hold_after_id is not None:
            try:
                self.after_cancel(self._hold_after_id)
            except tk.TclError:
                pass
            self._hold_after_id = None
        self._hold_start_time = None
        self._hold_progress = 0.0

    def _redraw(self) -> None:
        self.delete("all")
        w = max(20, self.winfo_width())
        h = max(20, self.winfo_height())

        if self._pressed and self._mode != "hold":
            fill_color = self._color_pressed
        elif self._hovered:
            fill_color = self._color_hover
        else:
            fill_color = self._color_normal

        pad = 2
        pts = build_rounded_rect_points(pad, pad, w - pad, h - pad, self._radius)
        self.create_polygon(pts, fill=fill_color, outline="", smooth=False)

        # 長押し時の進捗オーバーレイ
        if self._mode == "hold" and self._hold_progress > 0.0:
            fill_w = pad + (w - pad * 2) * self._hold_progress
            if fill_w > pad + 4:
                prog_pts = build_rounded_rect_points(
                    pad,
                    pad,
                    fill_w,
                    h - pad,
                    min(self._radius, (fill_w - pad) / 2.0),
                )
                self.create_polygon(
                    prog_pts, fill=self._color_progress, outline="", smooth=False
                )

        # テキスト描画
        cx = w / 2.0
        cy = h / 2.0

        if self._mode == "hold" and self._hold_progress > 0.0:
            remain = max(0.0, self._hold_seconds * (1.0 - self._hold_progress))
            display_title = (
                f"長押し中... あと {remain:.1f} 秒"
                if not self._compact
                else f"あと {remain:.1f}秒"
            )
            display_sub = "そのまま押し続けて解除" if not self._compact else ""
        else:
            display_title = self._title
            display_sub = self._subtitle

        if display_sub and not self._compact:
            self.create_text(
                cx,
                cy - 9,
                text=display_title,
                fill="#FFFFFF",
                font=(Theme.FONT_FAMILY, 12, "bold"),
            )
            self.create_text(
                cx,
                cy + 13,
                text=display_sub,
                fill="#F8FAFC",
                font=(Theme.FONT_FAMILY, 9),
            )
        else:
            font_size = 10 if self._compact else 12
            self.create_text(
                cx,
                cy,
                text=display_title,
                fill="#FFFFFF",
                font=(Theme.FONT_FAMILY, font_size, "bold"),
            )


class StatusBadgeCanvas(tk.Canvas):
    """待機中／ロック中を直感的に示すベクター風ステータスアイコン。"""

    def __init__(self, parent: tk.Misc, size: int = 48, bg: str = Theme.IDLE_BG) -> None:
        super().__init__(
            parent,
            width=size,
            height=size,
            bg=bg,
            highlightthickness=0,
            bd=0,
            takefocus=0,
        )
        self._size = size
        self.set_state(locked=False, bg=bg)

    def set_state(self, *, locked: bool, bg: str) -> None:
        self.configure(bg=bg)
        self.delete("all")
        s = self._size
        pad = 2

        if locked:
            circle_color = Theme.LOCKED_ACCENT
            self.create_oval(pad, pad, s - pad, s - pad, fill=circle_color, outline="")
            # 閉じた南京錠アイコン
            self.create_arc(
                s * 0.32,
                s * 0.21,
                s * 0.68,
                s * 0.56,
                start=0,
                extent=180,
                style=tk.ARC,
                outline="#FFFFFF",
                width=max(2, int(s * 0.08)),
            )
            body_pts = build_rounded_rect_points(
                s * 0.26, s * 0.44, s * 0.74, s * 0.77, radius=4
            )
            self.create_polygon(body_pts, fill="#FFFFFF", outline="")
            self.create_oval(
                s * 0.45, s * 0.55, s * 0.55, s * 0.65, fill=circle_color, outline=""
            )
        else:
            circle_color = Theme.IDLE_ACCENT
            self.create_oval(pad, pad, s - pad, s - pad, fill=circle_color, outline="")
            # 開いた南京錠アイコン
            self.create_arc(
                s * 0.36,
                s * 0.17,
                s * 0.72,
                s * 0.50,
                start=20,
                extent=160,
                style=tk.ARC,
                outline="#FFFFFF",
                width=max(2, int(s * 0.08)),
            )
            body_pts = build_rounded_rect_points(
                s * 0.26, s * 0.45, s * 0.74, s * 0.77, radius=4
            )
            self.create_polygon(body_pts, fill="#FFFFFF", outline="")
            self.create_oval(
                s * 0.45, s * 0.56, s * 0.55, s * 0.66, fill=circle_color, outline=""
            )


# =============================================================================
# メインデスクトップアプリケーション
# =============================================================================


class KeyCleanLockApp:
    """キーボード掃除用ロックアプリ本体。"""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.blocker = KeyboardBlocker()

        # アプリ状態
        self._is_locked = False
        self._is_compact = False
        self._lock_started_at: Optional[float] = None
        self._auto_unlock_deadline: Optional[float] = None
        self._auto_unlock_total_sec: float = 0.0
        self._blocked_count = 0
        self._last_key_name = "—"
        self._recent_keys: deque[str] = deque(maxlen=MAX_RECENT_KEYS)
        self._normal_geometry: Optional[str] = None
        self._ui_loop_id: Optional[str] = None
        self._hint_clear_id: Optional[str] = None
        self._compact_hint_text: Optional[str] = None
        self._compact_hint_until: float = 0.0

        # 設定変数
        self.unlock_mode_var = tk.StringVar(value=UNLOCK_MODE_SINGLE)
        self.auto_unlock_label_var = tk.StringVar(value=AUTO_UNLOCK_PRESETS[3][0])
        self.topmost_on_lock_var = tk.BooleanVar(value=True)
        self.sound_enabled_var = tk.BooleanVar(value=True)

        # 設定変更時の即時反映
        self.unlock_mode_var.trace_add("write", lambda *_: self._refresh_action_buttons())
        self.topmost_on_lock_var.trace_add("write", lambda *_: self._apply_topmost_state())

        self._configure_window()
        self._configure_styles()
        self._build_normal_view()
        self._build_compact_view()
        self._show_normal_view(initial=True)
        self._refresh_all_ui()

        self._start_ui_loop()

    # -------------------------------------------------------------------------
    # ウィンドウ・スタイル初期化
    # -------------------------------------------------------------------------

    def _configure_window(self) -> None:
        self.root.title(APP_TITLE)
        self.root.configure(bg=Theme.BG_APP)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # アイコン設定
        icon_path = get_resource_path("icon.ico")
        if icon_path.exists():
            try:
                self.root.iconbitmap(default=str(icon_path))
            except tk.TclError:
                pass

        # タイトルバーを常にライトモード固定
        force_light_titlebar(self.root)

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure(
            "Light.TCombobox",
            fieldbackground="#FFFFFF",
            background="#F1F5F9",
            foreground=Theme.TEXT_PRIMARY,
            bordercolor=Theme.BORDER_STRONG,
            arrowcolor=Theme.TEXT_SECONDARY,
            selectbackground=Theme.IDLE_ACCENT,
            selectforeground="#FFFFFF",
            padding=(8, 5),
        )
        style.map(
            "Light.TCombobox",
            fieldbackground=[("readonly", "#FFFFFF"), ("disabled", "#F1F5F9")],
            foreground=[("disabled", Theme.TEXT_MUTED)],
        )

        # Combobox ドロップダウンリストの配色もライトモードに固定
        self.root.option_add("*TCombobox*Listbox.background", "#FFFFFF")
        self.root.option_add("*TCombobox*Listbox.foreground", Theme.TEXT_PRIMARY)
        self.root.option_add("*TCombobox*Listbox.selectBackground", Theme.IDLE_ACCENT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
        self.root.option_add("*TCombobox*Listbox.font", (Theme.FONT_FAMILY, 9))

        style.configure(
            "Timer.Horizontal.TProgressbar",
            troughcolor=Theme.LOCKED_TRACK,
            background=Theme.LOCKED_ACCENT,
            bordercolor=Theme.LOCKED_BORDER,
            lightcolor=Theme.LOCKED_ACCENT,
            darkcolor=Theme.LOCKED_ACCENT,
            thickness=8,
        )

    # -------------------------------------------------------------------------
    # 通常ビューの構築
    # -------------------------------------------------------------------------

    def _build_normal_view(self) -> None:
        self.normal_frame = tk.Frame(self.root, bg=Theme.BG_APP, padx=16, pady=12)

        # --- ヘッダー ---
        header = tk.Frame(self.normal_frame, bg=Theme.BG_APP)
        header.pack(fill=tk.X, pady=(0, 9))

        title_wrap = tk.Frame(header, bg=Theme.BG_APP)
        title_wrap.pack(side=tk.LEFT, fill=tk.X, expand=True)

        tk.Label(
            title_wrap,
            text="KeyCleanLock",
            bg=Theme.BG_APP,
            fg=Theme.TEXT_PRIMARY,
            font=(Theme.FONT_FAMILY, 16, "bold"),
        ).pack(side=tk.LEFT)

        tk.Label(
            title_wrap,
            text=f" {APP_VERSION} ",
            bg="#E2E8F0",
            fg=Theme.TEXT_SECONDARY,
            font=(Theme.FONT_FAMILY, 8, "bold"),
            padx=5,
            pady=2,
        ).pack(side=tk.LEFT, padx=(8, 0), pady=(3, 0))

        self.btn_to_compact = self._create_secondary_button(
            header,
            text="ミニ表示にする",
            command=self._show_compact_view,
        )
        self.btn_to_compact.pack(side=tk.RIGHT)

        # --- ステータスカード ---
        self.status_card = tk.Frame(
            self.normal_frame,
            bg=Theme.IDLE_BG,
            highlightbackground=Theme.IDLE_BORDER,
            highlightthickness=1,
            padx=14,
            pady=10,
        )
        self.status_card.pack(fill=tk.X, pady=(0, 9))

        status_top = tk.Frame(self.status_card, bg=Theme.IDLE_BG)
        status_top.pack(fill=tk.X)
        self.status_top_row = status_top

        self.status_icon = StatusBadgeCanvas(status_top, size=46, bg=Theme.IDLE_BG)
        self.status_icon.pack(side=tk.LEFT, padx=(0, 12))

        status_text_col = tk.Frame(status_top, bg=Theme.IDLE_BG)
        status_text_col.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.status_text_col = status_text_col

        self.lbl_status_title = tk.Label(
            status_text_col,
            text="待機中（キーボード入力は有効です）",
            bg=Theme.IDLE_BG,
            fg=Theme.IDLE_TEXT,
            font=(Theme.FONT_FAMILY, 11, "bold"),
            anchor="w",
        )
        self.lbl_status_title.pack(fill=tk.X)

        self.lbl_status_desc = tk.Label(
            status_text_col,
            text="下のボタンをクリックすると、キーボード入力をすべて無効化します。",
            bg=Theme.IDLE_BG,
            fg=Theme.TEXT_SECONDARY,
            font=(Theme.FONT_FAMILY, 9),
            anchor="w",
            justify=tk.LEFT,
            wraplength=390,
        )
        self.lbl_status_desc.pack(fill=tk.X, pady=(2, 0))

        # タイマー表示行（ロック中のみ情報更新）
        self.timer_panel = tk.Frame(self.status_card, bg=Theme.IDLE_BG)
        self.timer_panel.pack(fill=tk.X, pady=(8, 0))

        timer_info_row = tk.Frame(self.timer_panel, bg=Theme.IDLE_BG)
        timer_info_row.pack(fill=tk.X)
        self.timer_info_row = timer_info_row

        self.lbl_elapsed = tk.Label(
            timer_info_row,
            text="経過時間: 00:00",
            bg=Theme.IDLE_BG,
            fg=Theme.TEXT_SECONDARY,
            font=(Theme.FONT_FAMILY, 9),
        )
        self.lbl_elapsed.pack(side=tk.LEFT)

        self.btn_extend_timer = self._create_secondary_button(
            timer_info_row,
            text="+1分延長",
            command=self._extend_auto_unlock_timer,
            padx=8,
            pady=2,
            font_size=8,
        )
        self.btn_extend_timer.pack(side=tk.RIGHT)

        self.lbl_remaining = tk.Label(
            timer_info_row,
            text="自動解除: 5分後に自動解除",
            bg=Theme.IDLE_BG,
            fg=Theme.TEXT_SECONDARY,
            font=(Theme.FONT_FAMILY, 9, "bold"),
        )
        self.lbl_remaining.pack(side=tk.RIGHT, padx=(0, 8))

        self.timer_progress = ttk.Progressbar(
            self.timer_panel,
            style="Timer.Horizontal.TProgressbar",
            orient=tk.HORIZONTAL,
            mode="determinate",
            maximum=100.0,
            value=0.0,
        )
        self.timer_progress.pack(fill=tk.X, pady=(6, 0))

        # --- メインアクションボタン ---
        self.action_button = InteractiveActionButton(
            self.normal_frame,
            height=58,
            radius=12,
            compact=False,
            on_trigger=self._handle_action_trigger,
            on_hint=self._show_temporary_hint,
        )
        self.action_button.pack(fill=tk.X, pady=(0, 5))

        self.lbl_action_hint = tk.Label(
            self.normal_frame,
            text="ロック中もマウス操作はそのまま使えます。",
            bg=Theme.BG_APP,
            fg=Theme.TEXT_MUTED,
            font=(Theme.FONT_FAMILY, 9),
            anchor="center",
        )
        self.lbl_action_hint.pack(fill=tk.X, pady=(0, 9))

        # --- ブロックモニターカード ---
        monitor_card = self._create_card(self.normal_frame)
        monitor_card.pack(fill=tk.X, pady=(0, 9))

        mon_header = tk.Frame(monitor_card, bg=Theme.BG_CARD)
        mon_header.pack(fill=tk.X, pady=(0, 8))

        tk.Label(
            mon_header,
            text="ブロック確認モニター（掃除チェック）",
            bg=Theme.BG_CARD,
            fg=Theme.TEXT_PRIMARY,
            font=(Theme.FONT_FAMILY, 10, "bold"),
        ).pack(side=tk.LEFT)

        self.btn_clear_log = self._create_secondary_button(
            mon_header,
            text="履歴クリア",
            command=self._clear_blocked_history,
            padx=8,
            pady=2,
            font_size=8,
        )
        self.btn_clear_log.pack(side=tk.RIGHT)

        stats_row = tk.Frame(monitor_card, bg=Theme.BG_CARD)
        stats_row.pack(fill=tk.X, pady=(0, 8))

        # 累計ブロック回数ボックス
        count_box = tk.Frame(
            stats_row,
            bg=Theme.BG_SUBTLE,
            highlightbackground=Theme.BORDER_CARD,
            highlightthickness=1,
            padx=10,
            pady=6,
        )
        count_box.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))

        tk.Label(
            count_box,
            text="ブロックしたキー入力",
            bg=Theme.BG_SUBTLE,
            fg=Theme.TEXT_MUTED,
            font=(Theme.FONT_FAMILY, 8),
            anchor="w",
        ).pack(fill=tk.X)

        self.lbl_blocked_count = tk.Label(
            count_box,
            text="0 回",
            bg=Theme.BG_SUBTLE,
            fg=Theme.TEXT_PRIMARY,
            font=(Theme.FONT_FAMILY, 13, "bold"),
            anchor="w",
        )
        self.lbl_blocked_count.pack(fill=tk.X)

        # 直前にブロックしたキーボックス
        last_box = tk.Frame(
            stats_row,
            bg=Theme.BG_SUBTLE,
            highlightbackground=Theme.BORDER_CARD,
            highlightthickness=1,
            padx=10,
            pady=6,
        )
        last_box.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))

        tk.Label(
            last_box,
            text="直前にブロックしたキー",
            bg=Theme.BG_SUBTLE,
            fg=Theme.TEXT_MUTED,
            font=(Theme.FONT_FAMILY, 8),
            anchor="w",
        ).pack(fill=tk.X)

        self.lbl_last_key = tk.Label(
            last_box,
            text="—",
            bg=Theme.BG_SUBTLE,
            fg=Theme.IDLE_ACCENT,
            font=(Theme.FONT_FAMILY, 13, "bold"),
            anchor="w",
        )
        self.lbl_last_key.pack(fill=tk.X)

        # 直近のキー履歴バッジ行
        self.recent_keys_frame = tk.Frame(monitor_card, bg=Theme.BG_CARD, height=28)
        self.recent_keys_frame.pack(fill=tk.X)
        self.recent_keys_frame.pack_propagate(False)
        self._render_recent_keys()

        # --- 設定カード ---
        settings_card = self._create_card(self.normal_frame)
        settings_card.pack(fill=tk.X, pady=(0, 9))

        tk.Label(
            settings_card,
            text="ロック・解除設定",
            bg=Theme.BG_CARD,
            fg=Theme.TEXT_PRIMARY,
            font=(Theme.FONT_FAMILY, 10, "bold"),
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 6))

        # 解除方法
        mode_row = tk.Frame(settings_card, bg=Theme.BG_CARD)
        mode_row.pack(fill=tk.X, pady=(0, 6))

        tk.Label(
            mode_row,
            text="マウス解除方法:",
            bg=Theme.BG_CARD,
            fg=Theme.TEXT_SECONDARY,
            font=(Theme.FONT_FAMILY, 9, "bold"),
            width=14,
            anchor="w",
        ).pack(side=tk.LEFT)

        mode_options = [
            ("クリック", UNLOCK_MODE_SINGLE),
            ("ダブルクリック", UNLOCK_MODE_DOUBLE),
            ("1.5秒長押し", UNLOCK_MODE_HOLD),
        ]
        self.radio_unlock_modes: list[tk.Radiobutton] = []
        for label_text, value in mode_options:
            rb = tk.Radiobutton(
                mode_row,
                text=label_text,
                variable=self.unlock_mode_var,
                value=value,
                bg=Theme.BG_CARD,
                fg=Theme.TEXT_PRIMARY,
                activebackground=Theme.BG_CARD,
                activeforeground=Theme.TEXT_PRIMARY,
                selectcolor="#FFFFFF",
                font=(Theme.FONT_FAMILY, 9),
                cursor="hand2",
                takefocus=0,
            )
            rb.pack(side=tk.LEFT, padx=(0, 10))
            self.radio_unlock_modes.append(rb)

        # 自動解除タイマー
        timer_row = tk.Frame(settings_card, bg=Theme.BG_CARD)
        timer_row.pack(fill=tk.X, pady=(0, 6))

        tk.Label(
            timer_row,
            text="自動解除タイマー:",
            bg=Theme.BG_CARD,
            fg=Theme.TEXT_SECONDARY,
            font=(Theme.FONT_FAMILY, 9, "bold"),
            width=14,
            anchor="w",
        ).pack(side=tk.LEFT)

        self.cmb_auto_unlock = ttk.Combobox(
            timer_row,
            textvariable=self.auto_unlock_label_var,
            values=[item[0] for item in AUTO_UNLOCK_PRESETS],
            state="readonly",
            style="Light.TCombobox",
            font=(Theme.FONT_FAMILY, 9),
            width=24,
            takefocus=0,
        )
        self.cmb_auto_unlock.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.cmb_auto_unlock.bind("<<ComboboxSelected>>", self._on_timer_preset_changed)

        # チェックボックスオプション
        opt_row = tk.Frame(settings_card, bg=Theme.BG_CARD)
        opt_row.pack(fill=tk.X)

        self.chk_topmost = tk.Checkbutton(
            opt_row,
            text="ロック中は常に最前面に表示",
            variable=self.topmost_on_lock_var,
            bg=Theme.BG_CARD,
            fg=Theme.TEXT_PRIMARY,
            activebackground=Theme.BG_CARD,
            activeforeground=Theme.TEXT_PRIMARY,
            selectcolor="#FFFFFF",
            font=(Theme.FONT_FAMILY, 9),
            cursor="hand2",
            takefocus=0,
        )
        self.chk_topmost.pack(side=tk.LEFT, padx=(0, 14))

        self.chk_sound = tk.Checkbutton(
            opt_row,
            text="開始・解除時に通知音を鳴らす",
            variable=self.sound_enabled_var,
            bg=Theme.BG_CARD,
            fg=Theme.TEXT_PRIMARY,
            activebackground=Theme.BG_CARD,
            activeforeground=Theme.TEXT_PRIMARY,
            selectcolor="#FFFFFF",
            font=(Theme.FONT_FAMILY, 9),
            cursor="hand2",
            takefocus=0,
        )
        self.chk_sound.pack(side=tk.LEFT)

        # --- 安全に関する注意バナー ---
        warn_card = tk.Frame(
            self.normal_frame,
            bg=Theme.WARN_BG,
            highlightbackground=Theme.WARN_BORDER,
            highlightthickness=1,
            padx=12,
            pady=8,
        )
        warn_card.pack(fill=tk.X)

        tk.Label(
            warn_card,
            text=(
                "※ Windows の仕様上、Ctrl + Alt + Delete の同時押しはブロックできません。\n"
                "※ 管理者権限で開いた別画面を選択中はロックが効かない場合があるため、"
                "本アプリを表示したまま掃除してください。"
            ),
            bg=Theme.WARN_BG,
            fg=Theme.WARN_TEXT,
            font=(Theme.FONT_FAMILY, 8),
            justify=tk.LEFT,
            anchor="w",
            wraplength=460,
        ).pack(fill=tk.X)

    # -------------------------------------------------------------------------
    # コンパクト（ミニバー）ビューの構築
    # -------------------------------------------------------------------------

    def _build_compact_view(self) -> None:
        self.compact_frame = tk.Frame(self.root, bg=Theme.BG_CARD, padx=12, pady=10)

        left_col = tk.Frame(self.compact_frame, bg=Theme.BG_CARD)
        left_col.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 10))

        top_line = tk.Frame(left_col, bg=Theme.BG_CARD)
        top_line.pack(fill=tk.X)

        self.compact_dot = tk.Canvas(
            top_line,
            width=12,
            height=12,
            bg=Theme.BG_CARD,
            highlightthickness=0,
            bd=0,
            takefocus=0,
        )
        self.compact_dot.pack(side=tk.LEFT, padx=(0, 6), pady=(2, 0))

        self.lbl_compact_status = tk.Label(
            top_line,
            text="待機中",
            bg=Theme.BG_CARD,
            fg=Theme.IDLE_TEXT,
            font=(Theme.FONT_FAMILY, 10, "bold"),
            anchor="w",
        )
        self.lbl_compact_status.pack(side=tk.LEFT)

        self.lbl_compact_meta = tk.Label(
            left_col,
            text="ブロック: 0回 ｜ 経過: 00:00",
            bg=Theme.BG_CARD,
            fg=Theme.TEXT_MUTED,
            font=(Theme.FONT_FAMILY, 8),
            anchor="w",
        )
        self.lbl_compact_meta.pack(fill=tk.X, pady=(2, 0))

        self.compact_action_btn = InteractiveActionButton(
            self.compact_frame,
            height=40,
            radius=9,
            compact=True,
            on_trigger=self._handle_action_trigger,
            on_hint=self._show_temporary_hint,
        )
        self.compact_action_btn.configure(width=155)
        self.compact_action_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_to_normal = self._create_secondary_button(
            self.compact_frame,
            text="通常表示",
            command=self._show_normal_view,
            padx=10,
            pady=6,
            font_size=9,
        )
        self.btn_to_normal.pack(side=tk.RIGHT)

    # -------------------------------------------------------------------------
    # 共通ウィジェット生成ヘルパー
    # -------------------------------------------------------------------------

    @staticmethod
    def _create_card(parent: tk.Misc) -> tk.Frame:
        return tk.Frame(
            parent,
            bg=Theme.BG_CARD,
            highlightbackground=Theme.BORDER_CARD,
            highlightthickness=1,
            padx=14,
            pady=9,
        )

    @staticmethod
    def _create_secondary_button(
        parent: tk.Misc,
        *,
        text: str,
        command: Callable[[], None],
        padx: int = 10,
        pady: int = 4,
        font_size: int = 9,
    ) -> tk.Button:
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            bg=Theme.BTN_SEC_BG,
            fg=Theme.TEXT_SECONDARY,
            activebackground=Theme.BTN_SEC_HOVER,
            activeforeground=Theme.TEXT_PRIMARY,
            relief=tk.SOLID,
            bd=1,
            highlightthickness=0,
            padx=padx,
            pady=pady,
            font=(Theme.FONT_FAMILY, font_size),
            cursor="hand2",
            takefocus=0,
        )
        btn.configure(highlightbackground=Theme.BORDER_STRONG)
        btn.bind(
            "<Enter>",
            lambda _e: btn.configure(bg=Theme.BTN_SEC_HOVER)
            if str(btn["state"]) != tk.DISABLED
            else None,
        )
        btn.bind("<Leave>", lambda _e: btn.configure(bg=Theme.BTN_SEC_BG))
        return btn

    # -------------------------------------------------------------------------
    # ビュー切替・ウィンドウ位置管理
    # -------------------------------------------------------------------------

    def _show_normal_view(self, initial: bool = False) -> None:
        self._is_compact = False
        self.compact_frame.pack_forget()
        self.normal_frame.pack(fill=tk.BOTH, expand=True)
        self.root.configure(bg=Theme.BG_APP)
        self.root.update_idletasks()

        req_w = max(510, self.normal_frame.winfo_reqwidth())
        req_h = self.normal_frame.winfo_reqheight()

        if initial or self._normal_geometry is None:
            screen_w = self.root.winfo_screenwidth()
            screen_h = self.root.winfo_screenheight()
            x = max(16, (screen_w - req_w) // 2)
            y = max(12, (screen_h - req_h) // 2 - 16)
            self.root.geometry(f"{req_w}x{req_h}+{x}+{y}")
        else:
            self.root.geometry(f"{req_w}x{req_h}{self._normal_geometry}")

        force_light_titlebar(self.root)
        self._refresh_all_ui()

    def _show_compact_view(self) -> None:
        if not self._is_compact:
            # 通常表示の現在位置 (+X+Y) を記憶
            geom = self.root.geometry()
            plus_idx = geom.find("+")
            if plus_idx != -1:
                self._normal_geometry = geom[plus_idx:]

        self._is_compact = True
        self.normal_frame.pack_forget()
        self.compact_frame.pack(fill=tk.BOTH, expand=True)
        self.root.configure(bg=Theme.BG_CARD)
        self.root.update_idletasks()

        req_w = max(470, self.compact_frame.winfo_reqwidth())
        req_h = max(64, self.compact_frame.winfo_reqheight())
        screen_w = self.root.winfo_screenwidth()
        x = max(20, (screen_w - req_w) // 2)
        y = 24
        self.root.geometry(f"{req_w}x{req_h}+{x}+{y}")

        force_light_titlebar(self.root)
        self._refresh_all_ui()

    # -------------------------------------------------------------------------
    # ロック制御ロジック
    # -------------------------------------------------------------------------

    def _get_selected_timer_seconds(self) -> int:
        selected = self.auto_unlock_label_var.get()
        for label, seconds in AUTO_UNLOCK_PRESETS:
            if label == selected:
                return seconds
        return 300

    def _handle_action_trigger(self) -> None:
        if self._is_locked:
            self._unlock_keyboard(reason="マウス操作によりキーボードロックを解除しました。")
        else:
            self._lock_keyboard()

    def _lock_keyboard(self) -> None:
        if self._is_locked:
            return

        ok, err_msg = self.blocker.start()
        if not ok:
            messagebox.showerror(
                "ロック開始エラー",
                f"キーボードロックを開始できませんでした。\n\n{err_msg}",
                parent=self.root,
            )
            return

        self._is_locked = True
        self._lock_started_at = time.monotonic()
        self._blocked_count = 0
        self._last_key_name = "—"
        self._recent_keys.clear()

        timer_sec = self._get_selected_timer_seconds()
        if timer_sec > 0:
            self._auto_unlock_total_sec = float(timer_sec)
            self._auto_unlock_deadline = self._lock_started_at + timer_sec
        else:
            self._auto_unlock_total_sec = 0.0
            self._auto_unlock_deadline = None

        self._apply_topmost_state()
        try:
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass

        if self.sound_enabled_var.get():
            play_feedback_sound("lock")

        self._refresh_all_ui()

    def _unlock_keyboard(self, reason: str = "") -> None:
        if not self._is_locked:
            self.blocker.stop()
            return

        self.blocker.stop()
        self._is_locked = False
        self._lock_started_at = None
        self._auto_unlock_deadline = None
        self._auto_unlock_total_sec = 0.0

        self._apply_topmost_state()

        if self.sound_enabled_var.get():
            play_feedback_sound("unlock")

        self._refresh_all_ui()
        if reason:
            self._show_temporary_hint(reason, duration_ms=4000)

    def _extend_auto_unlock_timer(self) -> None:
        if not self._is_locked or self._auto_unlock_deadline is None:
            return
        self._auto_unlock_deadline += 60.0
        self._auto_unlock_total_sec += 60.0
        self._update_timer_display()
        self._show_temporary_hint("自動解除タイマーを 1 分延長しました。", duration_ms=2500)

    def _on_timer_preset_changed(self, _event: tk.Event) -> None:
        if self._is_locked:
            timer_sec = self._get_selected_timer_seconds()
            if timer_sec > 0:
                self._auto_unlock_total_sec = float(timer_sec)
                self._auto_unlock_deadline = time.monotonic() + timer_sec
            else:
                self._auto_unlock_total_sec = 0.0
                self._auto_unlock_deadline = None
        self._update_timer_display()

    def _apply_topmost_state(self) -> None:
        should_topmost = bool(self._is_locked and self.topmost_on_lock_var.get())
        try:
            self.root.attributes("-topmost", should_topmost)
        except tk.TclError:
            pass

    def _clear_blocked_history(self) -> None:
        self._blocked_count = 0
        self._last_key_name = "—"
        self._recent_keys.clear()
        self._refresh_monitor_ui()

    # -------------------------------------------------------------------------
    # UI 更新・定期ポーリングループ
    # -------------------------------------------------------------------------

    def _start_ui_loop(self) -> None:
        self._tick_ui_loop()

    def _tick_ui_loop(self) -> None:
        if self._is_locked:
            # ブロックされたキーイベントをまとめて反映
            events = self.blocker.drain_events()
            if events:
                for ev in events:
                    self._blocked_count += 1
                    key_name = ev.display_name
                    self._last_key_name = key_name
                    self._recent_keys.appendleft(key_name)
                self._refresh_monitor_ui()

            # タイマー更新と自動解除チェック
            if self._auto_unlock_deadline is not None:
                remaining = self._auto_unlock_deadline - time.monotonic()
                if remaining <= 0:
                    self._unlock_keyboard(
                        reason="自動解除タイマーの満了により、キーボード入力を復帰しました。"
                    )
                else:
                    self._update_timer_display()
            else:
                self._update_timer_display()

        self._ui_loop_id = self.root.after(100, self._tick_ui_loop)

    def _refresh_all_ui(self) -> None:
        self._refresh_status_card()
        self._refresh_action_buttons()
        self._refresh_monitor_ui()
        self._update_timer_display()
        self._refresh_compact_header()

    def _refresh_status_card(self) -> None:
        if self._is_locked:
            self.root.title(f"[ロック中] {APP_TITLE}")
            bg = Theme.LOCKED_BG
            border = Theme.LOCKED_BORDER
            title_fg = Theme.LOCKED_TEXT
            title_text = "キーボードロック中（安全に掃除できます）"
            desc_text = "すべてのキー入力をブロック中です。掃除が終わったらマウスで解除してください。"
        else:
            self.root.title(APP_TITLE)
            bg = Theme.IDLE_BG
            border = Theme.IDLE_BORDER
            title_fg = Theme.IDLE_TEXT
            title_text = "待機中（キーボード入力は有効です）"
            desc_text = "下のボタンをクリックすると、キーボード入力をすべて無効化します。"

        self.status_card.configure(bg=bg, highlightbackground=border)
        self.status_top_row.configure(bg=bg)
        self.status_text_col.configure(bg=bg)
        self.timer_panel.configure(bg=bg)
        self.timer_info_row.configure(bg=bg)
        self.lbl_status_title.configure(bg=bg, fg=title_fg, text=title_text)
        self.lbl_status_desc.configure(bg=bg, text=desc_text)
        self.lbl_elapsed.configure(bg=bg)
        self.lbl_remaining.configure(bg=bg)
        self.status_icon.set_state(locked=self._is_locked, bg=bg)

    def _refresh_action_buttons(self) -> None:
        if not self._is_locked:
            self.action_button.configure_appearance(
                title="キーボードをロックして掃除を開始",
                subtitle="クリックするとすべてのキー入力を無効化します",
                mode=UNLOCK_MODE_SINGLE,
                color_normal=Theme.IDLE_ACCENT,
                color_hover=Theme.IDLE_HOVER,
                color_pressed=Theme.IDLE_PRESSED,
            )
            self.compact_action_btn.configure_appearance(
                title="ロック開始",
                mode=UNLOCK_MODE_SINGLE,
                color_normal=Theme.IDLE_ACCENT,
                color_hover=Theme.IDLE_HOVER,
                color_pressed=Theme.IDLE_PRESSED,
            )
            self._set_default_hint("ロック中もマウス操作はそのまま使えます。")
            return

        mode = self.unlock_mode_var.get()
        if mode == UNLOCK_MODE_DOUBLE:
            main_title = "ダブルクリックしてロック解除"
            main_sub = "誤クリック防止：ここを素早く2回クリックして復帰"
            compact_title = "ダブルクリック解除"
            default_hint = "解除するには赤いボタンを素早く2回クリックしてください。"
        elif mode == UNLOCK_MODE_HOLD:
            main_title = "1.5秒長押ししてロック解除"
            main_sub = "誤操作防止：ボタンを押したまま 1.5 秒キープして復帰"
            compact_title = "1.5秒長押し解除"
            default_hint = "解除するには赤いボタンを 1.5 秒間押し続けてください。"
        else:
            main_title = "クリックしてロック解除"
            main_sub = "掃除が終わったらここをクリックしてキーボードを復帰"
            compact_title = "クリックして解除"
            default_hint = "赤いボタンをクリックすると即座にキーボード入力が復帰します。"

        self.action_button.configure_appearance(
            title=main_title,
            subtitle=main_sub,
            mode=mode,
            color_normal=Theme.UNLOCK_BG,
            color_hover=Theme.UNLOCK_HOVER,
            color_pressed=Theme.UNLOCK_PRESSED,
            color_progress=Theme.UNLOCK_PROGRESS,
            hold_seconds=HOLD_UNLOCK_SECONDS,
        )
        self.compact_action_btn.configure_appearance(
            title=compact_title,
            mode=mode,
            color_normal=Theme.UNLOCK_BG,
            color_hover=Theme.UNLOCK_HOVER,
            color_pressed=Theme.UNLOCK_PRESSED,
            color_progress=Theme.UNLOCK_PROGRESS,
            hold_seconds=HOLD_UNLOCK_SECONDS,
        )
        self._set_default_hint(default_hint)

    def _refresh_monitor_ui(self) -> None:
        self.lbl_blocked_count.configure(text=f"{self._blocked_count} 回")
        self.lbl_last_key.configure(
            text=self._last_key_name,
            fg=Theme.LOCKED_ACCENT if self._is_locked and self._blocked_count > 0 else Theme.IDLE_ACCENT,
        )
        self._render_recent_keys()
        self._refresh_compact_header()

    def _render_recent_keys(self) -> None:
        for child in self.recent_keys_frame.winfo_children():
            child.destroy()

        if not self._recent_keys:
            tk.Label(
                self.recent_keys_frame,
                text="ロック中にキーを拭くと、ブロックされたキー名がここに表示されます。",
                bg=Theme.BG_CARD,
                fg=Theme.TEXT_MUTED,
                font=(Theme.FONT_FAMILY, 8),
                anchor="w",
            ).pack(side=tk.LEFT, pady=3)
            return

        tk.Label(
            self.recent_keys_frame,
            text="直近:",
            bg=Theme.BG_CARD,
            fg=Theme.TEXT_MUTED,
            font=(Theme.FONT_FAMILY, 8),
        ).pack(side=tk.LEFT, padx=(0, 6))

        for idx, key_name in enumerate(self._recent_keys):
            is_latest = idx == 0
            chip_bg = Theme.CHIP_LATEST_BG if is_latest else Theme.CHIP_BG
            chip_border = Theme.CHIP_LATEST_BORDER if is_latest else Theme.CHIP_BORDER
            chip_fg = Theme.CHIP_LATEST_TEXT if is_latest else Theme.TEXT_SECONDARY
            chip = tk.Label(
                self.recent_keys_frame,
                text=key_name,
                bg=chip_bg,
                fg=chip_fg,
                font=(Theme.FONT_FAMILY, 8, "bold" if is_latest else "normal"),
                padx=7,
                pady=2,
                highlightbackground=chip_border,
                highlightthickness=1,
            )
            chip.pack(side=tk.LEFT, padx=(0, 5))

    def _update_timer_display(self) -> None:
        if not self._is_locked or self._lock_started_at is None:
            self.lbl_elapsed.configure(text="経過時間: 00:00")
            timer_sec = self._get_selected_timer_seconds()
            if timer_sec > 0:
                self.lbl_remaining.configure(
                    text=f"自動解除設定: {self._format_mmss(timer_sec)}",
                    fg=Theme.TEXT_SECONDARY,
                )
            else:
                self.lbl_remaining.configure(
                    text="自動解除設定: なし",
                    fg=Theme.TEXT_MUTED,
                )
            self.timer_progress.configure(value=0.0)
            self.btn_extend_timer.configure(state=tk.DISABLED)
            self._refresh_compact_header()
            return

        elapsed = max(0.0, time.monotonic() - self._lock_started_at)
        self.lbl_elapsed.configure(
            text=f"経過時間: {self._format_mmss(elapsed, round_up=False)}"
        )

        if self._auto_unlock_deadline is not None and self._auto_unlock_total_sec > 0:
            remaining = max(0.0, self._auto_unlock_deadline - time.monotonic())
            ratio = min(100.0, max(0.0, (remaining / self._auto_unlock_total_sec) * 100.0))
            self.lbl_remaining.configure(
                text=f"自動解除まで: {self._format_mmss(remaining, round_up=True)}",
                fg=Theme.LOCKED_TEXT,
            )
            self.timer_progress.configure(value=ratio)
            self.btn_extend_timer.configure(state=tk.NORMAL)
        else:
            self.lbl_remaining.configure(
                text="自動解除: なし（手動解除）",
                fg=Theme.TEXT_SECONDARY,
            )
            self.timer_progress.configure(value=100.0)
            self.btn_extend_timer.configure(state=tk.DISABLED)

        self._refresh_compact_header()

    def _refresh_compact_header(self) -> None:
        self.compact_dot.delete("all")
        dot_color = Theme.LOCKED_ACCENT if self._is_locked else Theme.IDLE_ACCENT
        self.compact_dot.create_oval(1, 1, 11, 11, fill=dot_color, outline="")

        if self._is_locked:
            self.lbl_compact_status.configure(
                text="キーボードロック中",
                fg=Theme.LOCKED_TEXT,
            )
            if self._compact_hint_text and time.monotonic() < self._compact_hint_until:
                self.lbl_compact_meta.configure(
                    text=self._compact_hint_text, fg=Theme.IDLE_TEXT
                )
            else:
                self._compact_hint_text = None
                elapsed = (
                    max(0.0, time.monotonic() - self._lock_started_at)
                    if self._lock_started_at
                    else 0.0
                )
                if self._auto_unlock_deadline is not None:
                    rem = max(0.0, self._auto_unlock_deadline - time.monotonic())
                    meta = f"ブロック: {self._blocked_count}回 ｜ 残り: {self._format_mmss(rem, round_up=True)}"
                else:
                    meta = f"ブロック: {self._blocked_count}回 ｜ 経過: {self._format_mmss(elapsed, round_up=False)}"
                self.lbl_compact_meta.configure(text=meta, fg=Theme.TEXT_MUTED)
        else:
            self.lbl_compact_status.configure(
                text="待機中（入力有効）",
                fg=Theme.IDLE_TEXT,
            )
            if self._compact_hint_text and time.monotonic() < self._compact_hint_until:
                self.lbl_compact_meta.configure(
                    text=self._compact_hint_text, fg=Theme.IDLE_TEXT
                )
            else:
                self._compact_hint_text = None
                self.lbl_compact_meta.configure(
                    text=f"累計ブロック: {self._blocked_count}回 ｜ 右のボタンで開始",
                    fg=Theme.TEXT_MUTED,
                )

    def _set_default_hint(self, text: str) -> None:
        if self._hint_clear_id is not None:
            try:
                self.root.after_cancel(self._hint_clear_id)
            except tk.TclError:
                pass
            self._hint_clear_id = None
        self._compact_hint_text = None
        self._compact_hint_until = 0.0
        self.lbl_action_hint.configure(text=text, fg=Theme.TEXT_MUTED)

    def _show_temporary_hint(self, text: str, duration_ms: int = 3000) -> None:
        if self._hint_clear_id is not None:
            try:
                self.root.after_cancel(self._hint_clear_id)
            except tk.TclError:
                pass
        self.lbl_action_hint.configure(text=text, fg=Theme.IDLE_TEXT)
        self._compact_hint_text = text
        self._compact_hint_until = time.monotonic() + (duration_ms / 1000.0)
        self._refresh_compact_header()
        self._hint_clear_id = self.root.after(
            duration_ms, self._restore_default_hint
        )

    def _restore_default_hint(self) -> None:
        self._hint_clear_id = None
        self._compact_hint_text = None
        self._compact_hint_until = 0.0
        self._refresh_compact_header()
        if not self._is_locked:
            self.lbl_action_hint.configure(
                text="ロック中もマウス操作はそのまま使えます。",
                fg=Theme.TEXT_MUTED,
            )
            return

        mode = self.unlock_mode_var.get()
        if mode == UNLOCK_MODE_DOUBLE:
            msg = "解除するには赤いボタンを素早く2回クリックしてください。"
        elif mode == UNLOCK_MODE_HOLD:
            msg = "解除するには赤いボタンを 1.5 秒間押し続けてください。"
        else:
            msg = "赤いボタンをクリックすると即座にキーボード入力が復帰します。"
        self.lbl_action_hint.configure(text=msg, fg=Theme.TEXT_MUTED)

    @staticmethod
    def _format_mmss(seconds: float, round_up: bool = True) -> str:
        if seconds <= 0:
            total = 0
        elif round_up:
            total = int(math.ceil(seconds))
        else:
            total = int(seconds)
        minutes, secs = divmod(total, 60)
        return f"{minutes:02d}:{secs:02d}"

    # -------------------------------------------------------------------------
    # 安全終了処理
    # -------------------------------------------------------------------------

    def cleanup(self) -> None:
        if self._ui_loop_id is not None:
            try:
                self.root.after_cancel(self._ui_loop_id)
            except tk.TclError:
                pass
            self._ui_loop_id = None
        self.blocker.stop()

    def _on_close(self) -> None:
        self.cleanup()
        self.root.destroy()


# =============================================================================
# エントリポイント
# =============================================================================


def main() -> int:
    enable_dpi_awareness()

    if sys.platform != "win32":
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            APP_TITLE,
            "このアプリケーションは Windows 11 / Windows 10 専用です。",
        )
        root.destroy()
        return 1

    guard = SingleInstanceGuard(SINGLE_INSTANCE_MUTEX)
    if not guard.acquire():
        SingleInstanceGuard.focus_existing_window(
            (APP_TITLE, f"[ロック中] {APP_TITLE}")
        )
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(
            APP_TITLE,
            "KeyCleanLock はすでに起動しています。\n起動中のウィンドウをご利用ください。",
        )
        root.destroy()
        return 0

    root = tk.Tk()
    app = KeyCleanLockApp(root)
    try:
        root.mainloop()
    finally:
        app.cleanup()
        guard.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
