# -*- coding: utf-8 -*-
"""极简 Windows 托盘图标（纯 ctypes，零第三方依赖）。

给 drcom.py 的守护进程用：右下角一个状态点，鼠标悬停看状态，右击出菜单，
双击打开日志。不创建任何可见窗口，不占任务栏。

    t = Tray(on_action=fn)
    t.create()
    while True:
        t.pump()            # 每 0.1s 调一次，处理点击
        t.set_state("online")
        t.set_tooltip("校园网守护：在线")
    t.destroy()

颜色：online 绿 / offline 红 / paused 灰 / warn 黄
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes

WM_APP = 0x8000
WM_TRAY = WM_APP + 1

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4

WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_NULL = 0x0000

MF_STRING = 0x0000
TPM_RETURNCMD = 0x0100
TPM_RIGHTBUTTON = 0x0002
PM_REMOVE = 0x0001
SM_CXSMICON = 49

MENU_CHECK = 1001
MENU_LOG = 1002
MENU_DIR = 1003
MENU_CLIENT = 1004
MENU_EXIT = 1005
MENU_SETTINGS = 1006

MENU_TEXT = {
    MENU_SETTINGS: "打开设置窗口…",
    MENU_CHECK: "立即检测 / 重连",
    MENU_LOG: "打开今日日志",
    MENU_DIR: "打开程序目录",
    MENU_CLIENT: "打开 Dr.COM 客户端",
    MENU_EXIT: "退出守护（停止后台）",
}

COLORS = {
    "online": (0x50, 0xB0, 0x40),   # RGB 绿
    "offline": (0x40, 0x40, 0xE0),  # RGB 红
    "paused": (0x9E, 0x9E, 0x9E),   # RGB 灰
    "warn": (0x22, 0xA2, 0xD2),     # RGB 黄
}


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# --- 原型声明：一个都不能省 ------------------------------------------------
# 少声明一个，ctypes 就会把 64 位句柄当 c_int 传，碰上大句柄直接报
# "ArgumentError: argument 2: OverflowError: int too long to convert"。
_HDC = wintypes.HDC
_HANDLE = wintypes.HANDLE

user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                   wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                   wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.RegisterClassExW.restype = wintypes.WORD
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterWindowMessageW.restype = wintypes.UINT
user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.TrackPopupMenuEx.restype = wintypes.BOOL
user32.TrackPopupMenuEx.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                    wintypes.HWND, wintypes.LPVOID]
user32.CreateIconIndirect.restype = wintypes.HICON
user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
user32.DestroyIcon.argtypes = [wintypes.HICON]
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = _HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, _HDC]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.CreatePopupMenu.argtypes = []
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR]
user32.AppendMenuW.restype = wintypes.BOOL
user32.DestroyMenu.argtypes = [wintypes.HMENU]

gdi32.CreateCompatibleDC.argtypes = [_HDC]
gdi32.CreateCompatibleDC.restype = _HDC
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.CreateDIBSection.argtypes = [_HDC, ctypes.POINTER(BITMAPINFOHEADER), wintypes.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), _HANDLE, wintypes.DWORD]
gdi32.SelectObject.argtypes = [_HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.DeleteDC.argtypes = [_HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.UINT,
                               wintypes.UINT, ctypes.c_void_p]
gdi32.CreateBitmap.restype = wintypes.HBITMAP

kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE

shell32.Shell_NotifyIconW.restype = wintypes.BOOL
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]


def _make_icon(rgb: tuple[int, int, int], size: int) -> int:
    """画一个实心圆当图标（32 位带 alpha 的 DIB -> HICON）。"""
    r, g, b = rgb
    hdc_screen = user32.GetDC(0)
    mem = gdi32.CreateCompatibleDC(hdc_screen)
    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth = size
    bmi.biHeight = -size  # 负数 = 自上而下
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = 0  # BI_RGB
    bits = ctypes.c_void_p()
    hbmp = gdi32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    if hbmp:
        gdi32.SelectObject(mem, hbmp)
        buf = (ctypes.c_ubyte * (size * size * 4))()
        c = (size - 1) / 2.0
        rad = size / 2.0 - 0.6
        rad2 = rad * rad
        for y in range(size):
            for x in range(size):
                i = (y * size + x) * 4
                dx = x - c
                dy = y - c
                if dx * dx + dy * dy <= rad2:
                    buf[i], buf[i + 1], buf[i + 2], buf[i + 3] = b, g, r, 255
                else:
                    buf[i + 3] = 0
        ctypes.memmove(bits, buf, len(buf))
    mask = gdi32.CreateBitmap(size, size, 1, 1, None)
    ii = ICONINFO()
    ii.fIcon = 1
    ii.hbmMask = mask
    ii.hbmColor = hbmp
    hicon = user32.CreateIconIndirect(ctypes.byref(ii))
    if hbmp:
        gdi32.DeleteObject(hbmp)
    if mask:
        gdi32.DeleteObject(mask)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(0, hdc_screen)
    return hicon


class Tray:
    """右下角通知区图标。所有异常都在内部吞掉，绝不影响守护主循环。"""

    def __init__(self, on_action=None, tooltip: str = "校园网守护", promote_match: str = "校园网守护"):
        self.on_action = on_action          # fn(menu_id) -> None
        self.tooltip = tooltip
        self.promote_match = promote_match  # 用来自 AnimationSettings 里认出自己那条记录
        self.state = "paused"
        self.action = None                  # 主循环据此执行耗时动作
        self.hwnd = None
        self._hicons: dict[str, int] = {}
        self._hicon = None
        self._wndproc = None
        self._class_name = f"DrcomTrayWnd{os.getpid()}"
        self._taskbar_created = 0
        self._dead = False
        self.last_error = ""
        self.last_traceback = ""

    # ---------------------------------------------------------------- 可见区
    def _promote_registry(self) -> bool:
        """Win11 默认把新图标丢进“显示隐藏的图标”，这里把 IsPromoted 置 1 提到可见区。

        注意：同一个工具提示会有多条历史记录（旧的 python.exe / pythonw.exe 各一条），
        所以必须优先按 ExecutablePath 精确匹配——否则会把旧记录提升一遍，
        自己这条依旧躺在折叠区里。
        """
        try:
            import winreg
        except ImportError:
            return False
        base = r"Control Panel\NotifyIconSettings"
        exe_self = (sys.executable or "").lower()
        exact, loose = [], []
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base, 0, winreg.KEY_READ) as root:
                total = winreg.QueryInfoKey(root)[0]
                for i in range(total):
                    key_name = winreg.EnumKey(root, i)
                    tip = exe = ""
                    try:
                        with winreg.OpenKey(root, key_name, 0, winreg.KEY_READ) as sub:
                            try:
                                tip = str(winreg.QueryValueEx(sub, "InitialTooltip")[0])
                            except OSError:
                                pass
                            try:
                                exe = str(winreg.QueryValueEx(sub, "ExecutablePath")[0])
                            except OSError:
                                pass
                    except OSError:
                        continue
                    if exe_self and exe.lower() == exe_self:
                        exact.append(key_name)
                    elif self.promote_match and tip.startswith(self.promote_match):
                        loose.append(key_name)
        except OSError:
            return False

        targets = exact or loose
        if not targets:
            return False

        touched = False
        for key_name in targets:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base, 0, winreg.KEY_READ) as root:
                    with winreg.OpenKey(root, key_name, 0,
                                        winreg.KEY_READ | winreg.KEY_SET_VALUE) as sub:
                        try:
                            already = winreg.QueryValueEx(sub, "IsPromoted")[0] == 1
                        except OSError:
                            already = False
                        if not already:
                            winreg.SetValueEx(sub, "IsPromoted", 0, winreg.REG_DWORD, 1)
                        touched = True
            except OSError as exc:
                self.last_error = f"写注册表失败：{exc}"
        return touched

    # ---------------------------------------------------------------- 创建
    def create(self, promote: bool = True) -> bool:
        try:
            hinst = kernel32.GetModuleHandleW(None)
            self._wndproc = WNDPROC(self._on_message)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.style = 0
            wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
            wc.hInstance = hinst
            wc.lpszClassName = self._class_name
            if not user32.RegisterClassExW(ctypes.byref(wc)):
                err = ctypes.get_last_error()
                if err != 1410:      # ERROR_CLASS_ALREADY_EXISTS：同进程重复创建，没问题
                    self.last_error = f"RegisterClassExW 失败 {err}"
                    return False

            # WS_POPUP 且永不 ShowWindow：没有可见窗口，但能收到广播消息
            self.hwnd = user32.CreateWindowExW(
                0, self._class_name, "DrcomTray", 0x80000000,  # WS_POPUP
                0, 0, 0, 0, None, None, hinst, None,
            )
            if not self.hwnd:
                self.last_error = f"CreateWindowExW 失败 {ctypes.get_last_error()}"
                return False

            self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
            size = max(16, int(user32.GetSystemMetrics(SM_CXSMICON)))
            for name, rgb in COLORS.items():
                self._hicons[name] = _make_icon(rgb, size)
            self._hicon = self._hicons.get("paused")
            ok = self._add_icon()
            if not ok:
                self.last_error = f"Shell_NotifyIcon(NIM_ADD) 失败 {ctypes.get_last_error()}"
                return False
            if promote and self._promote_registry():
                # 改了 IsPromoted 后要让 Windows 重新读一次设置：删掉再加回来
                time.sleep(0.3)
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid()))
                time.sleep(0.2)
                self._add_icon()
            return True
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            import traceback as _tb
            self.last_traceback = _tb.format_exc()
            import os as _os
            if _os.environ.get("DRCOM_TRAY_DEBUG"):
                import traceback, sys as _s
                traceback.print_exc(file=_s.__stderr__ or _s.stdout)
            return False

    def _nid(self) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._hicon
        nid.szTip = self.tooltip[:127]
        return nid

    def _add_icon(self) -> bool:
        """NIM_ADD 偶尔会被系统拒（上一个进程的图标残留等），重试几次。"""
        for attempt in range(4):
            try:
                nid = self._nid()
                if shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                    return True
            except Exception:
                pass
            time.sleep(0.4 + attempt * 0.3)
        return False

    # ---------------------------------------------------------------- 更新
    def set_tooltip(self, text: str) -> None:
        text = (text or "")[:127]
        if text == self.tooltip:
            return
        self.tooltip = text
        try:
            if self.hwnd and not self._dead:
                nid = self._nid()
                shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
        except Exception:
            pass

    def set_state(self, state: str) -> None:
        if state == self.state:
            return
        self.state = state
        hicon = self._hicons.get(state) or self._hicons.get("paused")
        if not hicon:
            return
        self._hicon = hicon
        try:
            if self.hwnd and not self._dead:
                nid = self._nid()
                shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
        except Exception:
            pass

    # ---------------------------------------------------------------- 消息
    def _on_message(self, hwnd, msg, wparam, lparam):
        try:
            if msg == self._taskbar_created and self._taskbar_created:
                self._add_icon()          # 资源管理器重启后图标会消失，补回来
                return 0
            if msg == WM_TRAY:
                code = int(lparam) & 0xFFFF
                if code == WM_LBUTTONDBLCLK:
                    self.action = MENU_SETTINGS     # 双击图标 = 打开设置窗口
                elif code == WM_LBUTTONUP:
                    self.action = MENU_SETTINGS     # 单击也打开设置（比开日志更有用）
                elif code == WM_RBUTTONUP:
                    self._popup()
                return 0
            if msg == WM_DESTROY:
                self._dead = True
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _popup(self) -> None:
        try:
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            menu = user32.CreatePopupMenu()
            for mid in (MENU_SETTINGS, MENU_CHECK, MENU_LOG, MENU_DIR, MENU_CLIENT, MENU_EXIT):
                user32.AppendMenuW(menu, MF_STRING, mid, MENU_TEXT[mid])
            user32.SetForegroundWindow(self.hwnd)
            cmd = user32.TrackPopupMenuEx(
                menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, self.hwnd, None)
            user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
            user32.DestroyMenu(menu)
            if cmd:
                self.action = int(cmd)
        except Exception:
            pass

    # ---------------------------------------------------------------- 泵
    def pump(self) -> None:
        if self._dead or not self.hwnd:
            return
        try:
            msg = MSG()
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            pass

    def take_action(self) -> int | None:
        act, self.action = self.action, None
        return act

    def destroy(self) -> None:
        try:
            if self.hwnd and not self._dead:
                nid = self._nid()
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                user32.DestroyWindow(self.hwnd)
            for h in self._hicons.values():
                if h:
                    user32.DestroyIcon(h)
            self._hicons.clear()
        except Exception:
            pass
        finally:
            self._dead = True
            self.hwnd = None