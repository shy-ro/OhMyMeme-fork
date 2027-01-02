"""Windows 图片点击粘贴：仅向唤出面板前的可编辑控件发送粘贴快捷键。"""

import ctypes
import logging
import os
import threading
import time
from ctypes import wintypes as wt
from pathlib import Path

from .clipboard_util import _copy_image_windows

logger = logging.getLogger(__name__)
_busy = threading.Lock()


# 记录前台窗口与子控件，防止下载期间用户已切换目标。
class _GuiInfo(ctypes.Structure):
    _fields_ = [
        ("size", wt.DWORD),
        ("flags", wt.DWORD),
        ("active", wt.HWND),
        ("focus", wt.HWND),
        ("capture", wt.HWND),
        ("menu", wt.HWND),
        ("move", wt.HWND),
        ("caret", wt.HWND),
        ("rect", wt.RECT),
    ]


def capture_target():
    """返回外部前台窗口、焦点控件和进程。"""
    if os.name != "nt":
        return None
    user = ctypes.WinDLL("user32")
    info = _GuiInfo(ctypes.sizeof(_GuiInfo))
    if (
        not user.GetGUIThreadInfo(0, ctypes.byref(info))
        or not info.focus
        or info.flags & 0x1E
    ):
        return None
    pid = wt.DWORD()
    user.GetWindowThreadProcessId(wt.HWND(info.active), ctypes.byref(pid))
    if pid.value and pid.value != os.getpid():
        return info.active, info.focus, pid.value
    return None


# UIA 只查询控件属性，不读取输入内容。未知、密码及只读控件均不粘贴。
def _editable():
    import clr
    from System.Runtime.InteropServices import RuntimeEnvironment

    wpf = Path(RuntimeEnvironment.GetRuntimeDirectory()) / "WPF"
    for name in ("UIAutomationTypes", "UIAutomationClient"):
        clr.AddReference(str(wpf / (name + ".dll")))
    from System.Windows.Automation import (
        AutomationElement,
        ControlType,
        TextPattern,
        ValuePattern,
    )

    el = AutomationElement.FocusedElement
    if el is None:
        return False
    props = el.Current
    if (
        not props.HasKeyboardFocus
        or not props.IsEnabled
        or props.IsPassword
        or props.ControlType not in (ControlType.Edit, ControlType.Document)
    ):
        return False
    if el.GetCurrentPropertyValue(AutomationElement.IsValuePatternAvailableProperty):
        return not el.GetCurrentPattern(ValuePattern.Pattern).Current.IsReadOnly
    if el.GetCurrentPropertyValue(AutomationElement.IsTextPatternAvailableProperty):
        doc = el.GetCurrentPattern(TextPattern.Pattern).DocumentRange
        return doc.GetAttributeValue(TextPattern.IsReadOnlyAttribute) is False
    return False


# 一次提交 Ctrl+V 的按下与释放，不发送回车。
def _send_paste(user):
    # 对齐 Win32 INPUT 的联合体，兼容 32/64 位。
    class Input(ctypes.Structure):
        _fields_ = [
            ("kind", ctypes.c_size_t),
            ("vk", wt.WORD),
            ("scan", wt.WORD),
            ("flags", wt.DWORD),
            ("time", wt.DWORD),
            ("extra", ctypes.c_size_t),
            ("padding", ctypes.c_ubyte * 8),
        ]

    if any(user.GetAsyncKeyState(k) & 0x8000 for k in (16, 17, 18, 91, 92, 86)):
        return False
    keys = (Input * 4)(
        Input(1, 17), Input(1, 86), Input(1, 86, 0, 2), Input(1, 17, 0, 2)
    )
    return user.SendInput(4, keys, ctypes.sizeof(Input)) == 4


# 在原复制流程的 OpenClipboard 临界区内备份，关闭前记住写入序号。
class _Clipboard:
    # 句柄由系统和当前事务分别持有，按指针宽度传递。
    def __init__(self, owner, temporary):
        self.owner = wt.HWND(owner)
        self.temporary = temporary
        self.saved = []
        self.sequence = None
        self.user = ctypes.WinDLL("user32")
        self.kernel = ctypes.WinDLL("kernel32")
        self.user.GetClipboardOwner.restype = wt.HWND
        self.user.GetClipboardData.restype = wt.HANDLE
        self.user.SetClipboardData.restype = wt.HANDLE
        self.user.GetClipboardSequenceNumber.restype = wt.DWORD
        self.kernel.GlobalSize.restype = ctypes.c_size_t
        self.duplicate = ctypes.WinDLL("ole32").OleDuplicateData
        self.duplicate.restype = wt.HANDLE

    # 仅复制可独立持有的内存格式，遇到无法恢复的格式则保持原剪贴板。
    def open(self):
        if self.sequence is not None or not self.user.OpenClipboard(self.owner):
            return False
        if not self.temporary:
            return True
        try:
            fmt = 0
            size = 0
            for _ in range(self.user.CountClipboardFormats()):
                fmt = self.user.EnumClipboardFormats(fmt)
                if fmt == 2 and self.user.IsClipboardFormatAvailable(8):
                    continue  # CF_BITMAP 可由 CF_DIB 合成
                if fmt not in (1, 7, 8, 13, 15, 16, 17) and fmt < 0xC000:
                    raise ValueError
                handle = wt.HANDLE(self.user.GetClipboardData(fmt))
                n = self.kernel.GlobalSize(handle)
                size += n
                if not n or size > 64 * 1024 * 1024:
                    raise ValueError
                data = self.duplicate(handle, fmt, 0)
                if not data:
                    raise ValueError
                self.saved.append((fmt, wt.HANDLE(data)))
            return True
        except Exception:
            self.user.CloseClipboard()
            self.release()
            return False

    # 关闭时系统可能补齐位图格式并递增序号，关闭后再核对所有者。
    def close(self):
        self.user.CloseClipboard()
        self.sequence = self.user.GetClipboardSequenceNumber()

    # 序号和所有者都要匹配，避免覆盖粘贴期间的新内容。
    def current(self):
        return (
            self.user.GetClipboardOwner() == self.owner.value
            and self.sequence == self.user.GetClipboardSequenceNumber()
        )

    # 未转交系统的句柄由本进程释放。
    def release(self):
        for _, handle in self.saved:
            self.kernel.GlobalFree(handle)
        self.saved.clear()

    # 用户已复制新内容时不覆盖；短暂占用时等待释放。
    def restore(self):
        try:
            if not self.temporary or self.sequence is None:
                return True
            for _ in range(20):
                if self.user.OpenClipboard(self.owner):
                    try:
                        if not self.current():
                            return True
                        if not self.user.EmptyClipboard():
                            return False
                        ok = True
                        while self.saved:
                            fmt, handle = self.saved.pop(0)
                            if not self.user.SetClipboardData(fmt, handle):
                                self.kernel.GlobalFree(handle)
                                ok = False
                        return ok
                    finally:
                        self.user.CloseClipboard()
                time.sleep(0.025)
            return False
        finally:
            self.release()


# 仅当面板仍在前台时切回原窗口，不能抢走其他应用的焦点。
def _activate(ui, target, user):
    if not target or not ui._is_main_window_foreground():
        return False
    hwnd = wt.HWND(target[0])
    pid = wt.DWORD()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value != target[2] or not user.SetForegroundWindow(hwnd):
        return False
    for _ in range(15):
        if capture_target() == target:
            return _editable()
        time.sleep(0.02)
    return False


def paste_image(ui, target, path, keep):
    """返回粘贴请求、仅复制或未执行的状态。"""
    if not _busy.acquire(False):
        return "paste_busy"
    try:
        if not target and not keep:
            return "no_input"
        try:
            clip = _Clipboard(ui._window.native.Handle.ToInt64(), not keep)
        except Exception:
            return "clipboard_busy"
        try:
            ready = _activate(ui, target, clip.user) and capture_target() == target
        except Exception:
            logger.debug("无法确认粘贴目标", exc_info=True)
            ready = False
        if not ready and not keep:
            return "no_input"
        status = "copied_only" if keep else "no_input"
        try:
            if not _copy_image_windows(path, Path(path).suffix.lower(), clip):
                status = "clipboard_busy"
            elif (
                ready
                and capture_target() == target
                and clip.current()
                and _send_paste(clip.user)
            ):
                status = "copied_paste" if keep else "paste_requested"
                if not keep:
                    time.sleep(0.5)
        finally:
            restored = clip.restore()
        return status if restored else "restore_failed"
    finally:
        _busy.release()
