#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
江西理工大学（红旗校区）Dr.COM 有线校园网 —— 自动登录 / 断线自动重连

认证原理（本机实测确认）：
  * 校区使用城市热点 Dr.COM，网段 172.22.0.0/17，网关 172.22.0.1（Server: DrcomServer1.6）
  * 未认证时，任何 HTTP 请求会被网关 302 跳转到网页认证门户 http://172.22.255.35
  * 认证成功后客户端会拉起 PPP 隧道接口（名称 Dr.COM，拿公网 IP），
    此时门户地址不可达，所以"网页认证"只能在未登录状态下进行
  * 因此本工具两条路自动切换：
        1) 网页门户认证（纯 HTTP POST/GET，最轻量）
        2) Dr.COM 客户端守护（检测/启动/重启 DrClient.exe，让它自己完成私有协议认证）

用法：
    python drcom.py status          # 查看状态（在线/离线、客户端进程、门户地址）
    python drcom.py login           # 立即尝试登录一次（先试网页门户，再试客户端）
    python drcom.py logout          # 通过网页门户注销（方便测试）
    python drcom.py watch           # 常驻守护：一旦掉线自动重连（推荐，计划任务跑这个）
    python drcom.py watch --once    # 只检查一次、按需重连后退出（可配合定时任务）
    python drcom.py client          # 仅做客户端守护（不管网页认证）

配置：同目录 config.json（首次运行会自动生成模板）
依赖：仅 Python 3.7+ 标准库
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.parse
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# 打包成 exe 后 __file__ 指向临时解包目录，必须用 exe 所在目录
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
LOG_DIR = APP_DIR / "logs"
LOCK_PATH = APP_DIR / ".watch.lock"
STATUS_PATH = LOG_DIR / "status.json"
# GUI 通过这两个文件给守护发指令（不受权限限制，不用提权也能停）
CHECK_FLAG = APP_DIR / ".check_now"
STOP_FLAG = APP_DIR / ".stop_now"

VERSION = "1.3.0"

DEFAULT_CONFIG = {
    "_readme": "username/password 填学号和密码；不想用网页认证就把 portal_login 设为 false",
    "username": "",
    "password": "",
    "portal": "",
    "portal_candidates": [
        "http://172.22.255.35",
        "http://172.22.255.37",
        "http://172.22.255.36",
    ],
    "gateway": "172.22.0.1",
    "probe_targets": [["223.5.5.5", 443], ["180.101.50.242", 443], ["119.29.29.29", 443]],
    "health_urls": [
        "http://connect.rom.miui.com/generate_204",
        "http://www.gstatic.com/generate_204",
    ],
    "check_interval": 20,
    "fail_threshold": 2,
    "portal_login": True,
    "client_guard": True,
    "client_exe": r"C:\Drcom\DrUpdateClient\DrMain.exe",
    "client_exe_fallbacks": [r"C:\Drcom\DrUpdateClient\DrClient.exe"],
    "client_restart_cooldown": 150,
    "client_restart_max": 3,
    "auth_wait_seconds": 180,
    "auto_confirm_dialog": True,
    "dialog_title": "网络选择",
    "dialog_button": "确定",
    "dialog_choice": "校园电信",
    "enabled": True,
    "tray_icon": True,
    "tray_promote": True,
    "login_timeout": 6.0,
    "verbose": False,
}


# ----------------------------------------------------------------------------- 输出
def _setup_console() -> None:
    """让中文在 GBK 控制台和 UTF-8 终端下都能正常显示。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg: str, *, quiet: bool = False) -> None:
    line = f"[{_now()}] {msg}"
    if not quiet:
        try:
            print(line, flush=True)
        except Exception:
            print(line.encode("ascii", "replace").decode("ascii"), flush=True)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        path = LOG_DIR / f"auto_login_{datetime.now():%Y%m%d}.log"
        if path.exists() and path.stat().st_size > 2 * 1024 * 1024:
            path.replace(path.with_suffix(".log.old"))
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


# ----------------------------------------------------------------------------- 配置
def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            user_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
            if isinstance(user_cfg, dict):
                cfg.update(user_cfg)
        except Exception as exc:
            print(f"! config.json 解析失败（{exc}），使用默认配置", file=sys.stderr)
    else:
        try:
            CONFIG_PATH.write_text(
                json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(f"* 已生成配置模板：{CONFIG_PATH}（请填写学号和密码）")
        except Exception:
            pass
    cfg["probe_targets"] = [tuple(t) for t in cfg.get("probe_targets", [])]
    return cfg


# ----------------------------------------------------------------------------- HTTP（裸 socket，绕开系统代理）
@dataclass
class Resp:
    status: int = 0
    headers: dict = field(default_factory=dict)
    text: str = ""
    error: str = ""

    @property
    def location(self) -> str:
        return self.headers.get("location", "")


def http_request(
    method: str,
    url: str,
    *,
    body: str | None = None,
    timeout: float = 6.0,
    limit: int = 200_000,
    headers: dict | None = None,
) -> Resp:
    """极简 HTTP 客户端：直接建 TCP 连接，不走任何代理（系统里开着 127.0.0.1:7897 也不影响）。"""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return Resp(error=f"非法 URL: {url}")
    host, port = parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
    path = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
    is_https = parts.scheme == "https"
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        if is_https:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            sock = ctx.wrap_socket(sock, server_hostname=host)
    except OSError as exc:
        return Resp(error=f"连接失败 {host}:{port} -> {exc}")

    host_hdr = host if port in (80, 443) else f"{host}:{port}"
    hdrs = {
        "Host": host_hdr,
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) jxust-drcom/" + VERSION,
        "Accept": "*/*",
        "Connection": "close",
    }
    if headers:
        hdrs.update(headers)
    data = b""
    if body is not None:
        data = body.encode("utf-8")
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        hdrs["Content-Length"] = str(len(data))

    raw = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
    try:
        sock.sendall(raw.encode("latin-1") + data)
        chunks, total = [], 0
        while total < limit:
            buf = sock.recv(8192)
            if not buf:
                break
            chunks.append(buf)
            total += len(buf)
    except OSError as exc:
        return Resp(error=f"收发失败 -> {exc}")
    finally:
        try:
            sock.close()
        except Exception:
            pass

    payload = b"".join(chunks)
    head, _, rest = payload.partition(b"\r\n\r\n")
    lines = head.decode("latin-1", "replace").split("\r\n")
    resp = Resp()
    if lines and lines[0]:
        m = re.match(r"HTTP/\d(?:\.\d)?\s+(\d{3})", lines[0])
        resp.status = int(m.group(1)) if m else 0
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            resp.headers[k.strip().lower()] = v.strip()
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            resp.text = rest.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        resp.text = rest.decode("utf-8", "replace")
    return resp


def tcp_open(host: str, port: int, timeout: float = 2.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# ----------------------------------------------------------------------------- 在线判定
def _is_internal_host(url: str) -> bool:
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except Exception:
        return False
    if not host:
        return False
    return bool(
        re.match(r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", host)
        or host.startswith("portal")
        or "dr.com" in host.lower()
    )


@dataclass
class State:
    online: bool
    tcp_ok: bool
    http_verdict: str  # online / offline / unknown
    detail: str = ""


def check_state(cfg: dict) -> State:
    tcp_ok = False
    last = ""
    for host, port in cfg["probe_targets"]:
        if tcp_open(host, port, 2.5):
            tcp_ok = True
            break
        last = f"{host}:{port} 不通"
    if not tcp_ok:
        return State(False, False, "offline", last or "全部探测目标不通")

    verdict, detail = "unknown", ""
    for url in cfg.get("health_urls", []):
        r = http_request("GET", url, timeout=4.0)
        if r.error:
            detail = r.error
            continue
        loc = r.location
        if loc and _is_internal_host(loc):
            return State(False, True, "offline", f"被劫持跳转 -> {loc}")
        if r.status in (301, 302, 303, 307, 308):
            return State(False, True, "offline", f"HTTP {r.status} 跳转 -> {loc or '?'}")
        if r.status in (200, 204):
            return State(True, True, "online", f"HTTP {r.status} 正常")
        verdict, detail = "unknown", f"HTTP {r.status}"

    if verdict == "unknown":
        # 拿不到结论时退化为"能连通即在线"
        return State(True, True, "unknown", detail or "仅 TCP 通")
    return State(False, True, "offline", detail)


def quick_online(cfg: dict) -> bool:
    """便宜的在线初判：只对前两个目标做 TCP 握手（2 秒超时），用来高频轮询。"""
    for host, port in cfg["probe_targets"][:2]:
        if tcp_open(host, port, 2.0):
            return True
    return False


# ----------------------------------------------------------------------------- 网页门户
def discover_portal(cfg: dict) -> list[str]:
    """尽力找出真实的认证门户地址：先看网关/健康检查的 302 跳转，再用配置兜底。"""
    found: list[str] = []

    def add(url: str) -> None:
        if not url:
            return
        url = url.strip()
        if url.startswith("/"):  # 相对跳转，无法定位主机
            return
        if not url.lower().startswith("http"):
            return
        base = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(url))
        if base not in found:
            found.append(base)

    if cfg.get("portal"):
        add(cfg["portal"])

    gw = cfg.get("gateway")
    if gw:
        r = http_request("GET", f"http://{gw}/", timeout=3.5)
        if not r.error:
            add(r.location)

    for url in cfg.get("health_urls", []):
        r = http_request("GET", url, timeout=3.5)
        if not r.error and r.location and _is_internal_host(r.location):
            add(r.location)

    for candidate in cfg.get("portal_candidates", []):
        add(candidate)

    return found


def _login_ok(resp: Resp) -> tuple[bool, str]:
    """判断 Dr.COM 返回包是否表示登录成功。"""
    text = (resp.text or "").strip()
    if resp.error:
        return False, resp.error
    if not text:
        return False, f"空响应 (HTTP {resp.status})"
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            data = json.loads(m.group(0))
        except Exception:
            data = None
        if isinstance(data, dict):
            for key in ("result", "ret", "code", "status"):
                if key in data:
                    val = data[key]
                    msg = str(data.get("msg") or data.get("message") or "")
                    if str(val) in ("1", "0") and key == "code":
                        return str(val) == "0", f"{key}={val} {msg}".strip()
                    if str(val) == "1":
                        return True, f"{key}=1 {msg}".strip()
                    return False, f"{key}={val} {msg}".strip()
    low = text.lower()
    if any(k in low for k in ("成功", "success", "logon ok", "welcome")):
        return True, text[:120]
    if any(k in low for k in ("失败", "错误", "error", "fail", "密码", "不存在", "禁用")):
        return False, text[:160]
    return False, f"无法判定 (HTTP {resp.status}): {text[:160]}"


def portal_login(cfg: dict, *, dry_run: bool = False) -> tuple[bool, str]:
    user = str(cfg.get("username") or "").strip()
    pwd = str(cfg.get("password") or "").strip()
    if not user or not pwd:
        return False, "config.json 里没有填 username/password，跳过网页认证"
    if not cfg.get("portal_login", True):
        return False, "配置中已关闭网页认证（portal_login=false）"

    u = urllib.parse.quote(user, safe="")
    p = urllib.parse.quote(pwd, safe="")
    timeout = float(cfg.get("login_timeout", 6.0))

    strategies = [
        (
            "GET",
            "/drcom/login?callback=dr1003&DDDDD={u}&upass={p}&0MKKey=123456&R1=0&R2=&R3=0"
            "&R6=0&para=00&v6ip=&terminal_type=1&lang=zh-cn&jsVersion=4.1&v=1234",
            None,
        ),
        (
            "POST",
            "/drcom/login?callback=dr1003",
            "DDDDD={u}&upass={p}&0MKKey=123456&R1=0&R2=&R3=0&R6=0&para=00&v6ip="
            "&terminal_type=1&lang=zh-cn&jsVersion=4.1&v=1234",
        ),
        (
            "POST",
            "/a70.htm",
            "DDDDD={u}&upass={p}&R1=00&R2=&R3=0&R6=0&para=00&0MKKey=123456",
        ),
        (
            "GET",
            "/a70.htm?DDDDD={u}&upass={p}&R1=00&R2=&R3=0&R6=0&para=00&0MKKey=123456",
            None,
        ),
    ]

    portals = discover_portal(cfg)
    if not portals:
        return False, "找不到认证门户地址（可手动在 config.json 填 portal）"
    if dry_run:
        return False, f"[dry-run] 门户候选={portals}，策略={[s[0] + ' ' + s[1].split('?')[0] for s in strategies]}"

    errors: list[str] = []
    for base in portals:
        for method, path_tmpl, body_tmpl in strategies:
            url = base.rstrip("/") + path_tmpl.format(u=u, p=p)
            body = body_tmpl.format(u=u, p=p) if body_tmpl else None
            if cfg.get("verbose"):
                log(f"  尝试 {method} {url.split('?')[0]}", quiet=True)
            r = http_request(method, url, body=body, timeout=timeout)
            ok, msg = _login_ok(r)
            if ok:
                return True, f"{base} {method} 成功：{msg}"
            errors.append(f"{base}{path_tmpl.split('?')[0]} -> {msg}")
            # 门户连不上就别在这台主机上浪费更多策略
            if r.error and "连接失败" in r.error:
                break
    return False, "；".join(errors[-4:])


def portal_logout(cfg: dict) -> tuple[bool, str]:
    user = str(cfg.get("username") or "").strip()
    if not user:
        return False, "config.json 里没有填 username"
    u = urllib.parse.quote(user, safe="")
    urls = [
        f"{base.rstrip('/')}/drcom/logout?callback=dr1003&DDDDD={u}"
        for base in discover_portal(cfg)
    ]
    for url in urls:
        r = http_request("GET", url, timeout=float(cfg.get("login_timeout", 6.0)))
        if not r.error and (r.status == 200):
            ok, msg = _login_ok(r)
            if ok or "成功" in r.text or "success" in r.text.lower():
                return True, f"{url.split('/drcom')[0]} 注销成功"
            return True, f"已请求注销：{r.text[:120]}"
    return False, "注销请求失败（一般是因为当前已在线，门户不可达）"


# ----------------------------------------------------------------------------- Win32 弹窗（网络选择）
_USER32 = None


def _u32():
    """惰性加载 user32 并设好 argtypes（64 位下不设会崩）。"""
    global _USER32
    if _USER32 is None:
        import ctypes
        from ctypes import wintypes

        u = ctypes.WinDLL("user32", use_last_error=True)
        u.FindWindowW.restype = wintypes.HWND
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.SendMessageW.restype = ctypes.c_ssize_t
        u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.IsWindow.argtypes = [wintypes.HWND]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        _USER32 = (u, ctypes, wintypes)
    return _USER32


def _enum_windows(parent: int, visit) -> None:
    u, ctypes, wintypes = _u32()
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    fn = proto(lambda h, _l: visit(int(h)))
    if parent:
        u.EnumChildWindows(parent, fn, 0)
    else:
        u.EnumWindows(fn, 0)


def list_toplevel_windows() -> list[tuple[int, str, str]]:
    if os.name != "nt":
        return []
    u, ctypes, wintypes = _u32()
    out: list[tuple[int, str, str]] = []

    def visit(h: int) -> bool:
        title = ctypes.create_unicode_buffer(512)
        cls = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(h, title, 512)
        u.GetClassNameW(h, cls, 256)
        out.append((h, title.value, cls.value))
        return True

    _enum_windows(0, visit)
    return out


def child_controls(hwnd: int) -> list[dict]:
    u, ctypes, wintypes = _u32()
    out: list[dict] = []

    def visit(h: int) -> bool:
        title = ctypes.create_unicode_buffer(512)
        cls = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(h, title, 512)
        u.GetClassNameW(h, cls, 256)
        out.append({"hwnd": h, "text": title.value.strip(), "cls": cls.value})
        return True

    try:
        _enum_windows(hwnd, visit)
    except Exception:
        pass
    return out


def find_dialog(title_substr: str) -> tuple[int, str] | None:
    """按标题子串找顶层窗口，优先返回可见的。"""
    if os.name != "nt":
        return None
    u, _ctypes, _wintypes = _u32()
    hits = [w for w in list_toplevel_windows() if title_substr and title_substr in w[1]]
    for h, t, _c in hits:
        if u.IsWindowVisible(h):
            return h, t
    return (hits[0][0], hits[0][1]) if hits else None


def _gone(hwnd: int) -> bool:
    u, _ctypes, _wintypes = _u32()
    return not u.IsWindow(hwnd) or not u.IsWindowVisible(hwnd)


def _wait_gone(hwnd: int, tries: int = 6, gap: float = 0.2) -> bool:
    for _ in range(tries):
        time.sleep(gap)
        if _gone(hwnd):
            return True
    return False


def _mouse_click(ctrl: int) -> None:
    """给自绘按钮用：往控件窗口里发一对鼠标按下/抬起（坐标取客户区中心）。"""
    u, ctypes, wintypes = _u32()
    rect = wintypes.RECT()
    try:
        u.GetClientRect(ctrl, ctypes.byref(rect))
    except Exception:
        return
    x = max((rect.right - rect.left) // 2, 1)
    y = max((rect.bottom - rect.top) // 2, 1)
    lp = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
    u.PostMessageW(ctrl, 0x0201, 1, lp)  # WM_LBUTTONDOWN + MK_LBUTTON
    time.sleep(0.05)
    u.PostMessageW(ctrl, 0x0202, 0, lp)  # WM_LBUTTONUP


def _select_combo(combo: int, want: str) -> bool:
    """在标准 COMBOBOX 里按文字选中（自绘下拉框会返回 0，忽略即可）。"""
    u, ctypes, wintypes = _u32()
    try:
        count = int(u.SendMessageW(combo, 0x0146, 0, 0))  # CB_GETCOUNT
    except Exception:
        return False
    for i in range(min(count, 64)):
        buf = ctypes.create_unicode_buffer(256)
        u.SendMessageW(combo, 0x0148, i, ctypes.addressof(buf))  # CB_GETLBTEXT
        if want and want in buf.value:
            u.SendMessageW(combo, 0x014E, i, 0)  # CB_SETCURSEL
            return True
    return False


_LAST_DIALOG_LOG = 0.0


def auto_confirm_network_dialog(cfg: dict) -> str:
    """自动点掉客户端的「网络选择」弹窗（不点它，认证会一直卡着）。

    返回 absent / disabled / clicked:<方法> / no-button / blocked / error
    """
    global _LAST_DIALOG_LOG
    if not cfg.get("auto_confirm_dialog", True):
        return "disabled"
    if os.name != "nt":
        return "absent"

    title = str(cfg.get("dialog_title") or "网络选择")
    btn_text = str(cfg.get("dialog_button") or "确定")
    want_net = str(cfg.get("dialog_choice") or "")

    try:
        found = find_dialog(title)
    except Exception as exc:
        log(f"  ! 弹窗检测出错：{exc}", quiet=True)
        return "error"
    if not found:
        return "absent"

    dlg, dlg_title = found
    controls = child_controls(dlg)

    # 先按需选中网络（例如「校园电信」）
    if want_net:
        for c in controls:
            if "combo" in c["cls"].lower():
                _select_combo(c["hwnd"], want_net)
                break

    # 找「确定」按钮：先按文字，再退回第一个按钮类控件
    targets = [c for c in controls if btn_text and btn_text in c["text"]]
    if not targets:
        targets = [c for c in controls if "button" in c["cls"].lower()]
    if not targets:
        if time.time() - _LAST_DIALOG_LOG > 10:
            _LAST_DIALOG_LOG = time.time()
            names = ", ".join(f"{c['cls']}:{c['text']}" for c in controls[:12])
            log(f"  ! 发现「{dlg_title}」但认不出确定按钮，控件有：{names}", quiet=True)
        return "no-button"

    ctrl = targets[0]["hwnd"]
    u, _ctypes, _wintypes = _u32()

    for method, action in (
        ("bm_click", lambda: u.PostMessageW(ctrl, 0x00F5, 0, 0)),   # BM_CLICK
        ("mouse", lambda: _mouse_click(ctrl)),
        ("wm_command", lambda: u.PostMessageW(dlg, 0x0111, 1, ctrl)),  # WM_COMMAND IDOK
    ):
        try:
            action()
        except Exception:
            continue
        if _wait_gone(dlg):
            if time.time() - _LAST_DIALOG_LOG > 5:
                _LAST_DIALOG_LOG = time.time()
                log(f"  ✔ 已自动点掉「{dlg_title}」的「{btn_text}」（{method}）", quiet=True)
            return f"clicked:{method}"

    if time.time() - _LAST_DIALOG_LOG > 10:
        _LAST_DIALOG_LOG = time.time()
        if not is_elevated():
            log("  ! 检测到「%s」弹窗，但当前非管理员权限，点不动它" % dlg_title, quiet=True)
            log("    请用「启动守护-管理员.bat」启动，或手动点一下「%s」" % btn_text, quiet=True)
        else:
            log("  ! 「%s」弹窗点了没反应，可能要手动点一次「%s」" % (dlg_title, btn_text), quiet=True)
    return "blocked"


def wait_for_online(cfg: dict, seconds: float | None = None, note: str = "等待认证") -> bool:
    """轮询等待上线；期间顺手把「网络选择」弹窗点掉。"""
    wait_s = float(seconds if seconds is not None else cfg.get("auth_wait_seconds", 180))
    deadline = time.time() + wait_s
    next_note = time.time() + 30
    while time.time() < deadline:
        _tray_sleep(3, cfg)
        if _WANT_EXIT:
            return False
        auto_confirm_network_dialog(cfg)
        if quick_online(cfg) and check_state(cfg).online:
            return True
        if time.time() >= next_note:
            left = max(int(deadline - time.time()), 0)
            log(f"  … 仍在{note}（剩余 {left} 秒）", quiet=True)
            next_note = time.time() + 30
    return False


# ----------------------------------------------------------------------------- 后台静默执行
# pythonw.exe 没有控制台：此时每调用一次 tasklist / taskkill / netsh 这种控制台程序，
# Windows 都会给它新建一个控制台窗口 —— 就是我们看到的一闪而过的黑窗。
# 统一用 CREATE_NO_WINDOW + STARTF_USESHOWWINDOW(HIDE) 压掉。
NO_WINDOW = 0x08000000
_HIDE_STARTUP = None


def _hide_startup():
    global _HIDE_STARTUP
    if _HIDE_STARTUP is None and os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0  # SW_HIDE
        _HIDE_STARTUP = si
    return _HIDE_STARTUP


def run_hidden(cmd, *, timeout: float = 20, capture: bool = True, check: bool = False):
    """静默执行外部命令，绝不弹控制台窗口。"""
    kw = {"timeout": timeout, "check": check}
    if capture:
        kw["capture_output"] = True
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", NO_WINDOW)
        kw["startupinfo"] = _hide_startup()
    return subprocess.run(cmd, **kw)


def _decode_out(data: bytes) -> str:
    """控制台程序输出按 OEM 代码页解码（中文系统上是 cp936）。"""
    for enc in ("mbcs", "gbk", "utf-8"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", "replace")


# ----------------------------------------------------------------------------- 托盘图标
_TRAY = None
_WANT_EXIT = False
_FORCE_CHECK = False

MENU_SETTINGS, MENU_CHECK, MENU_LOG, MENU_DIR, MENU_CLIENT, MENU_EXIT = (
    1006, 1001, 1002, 1003, 1004, 1005)


def _open_settings() -> None:
    """从托盘打开发置窗口：重新跑一次自己（不带参数就是 GUI）。"""
    try:
        if getattr(sys, "frozen", False):
            cmd = [sys.executable]
        else:
            cmd = [sys.executable, str(APP_DIR / "gui.py")]
        flags = getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen(
            cmd, cwd=str(APP_DIR), close_fds=True, creationflags=flags,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        log(f"  ! 打开设置窗口失败：{exc}")


def _open_path(path) -> None:
    try:
        os.startfile(str(path))
    except Exception as exc:
        print(f"  ! 打开失败：{exc}")


def _tray_start(cfg: dict):
    """创建右下角托盘图标。失败也不影响守护（只是没有可视化入口）。"""
    global _TRAY
    if not cfg.get("tray_icon", True) or os.name != "nt":
        return None
    try:
        from tray import Tray
        t = Tray(tooltip="校园网守护")
        if t.create(promote=bool(cfg.get("tray_promote", True))):
            _TRAY = t
            return t
        log(f"  ! 托盘图标创建失败：{t.last_error or '未知原因'}（稍后重试，守护照常工作）", quiet=True)
        try:
            t.destroy()
        except Exception:
            pass
    except Exception as exc:
        log(f"  ! 托盘图标不可用：{type(exc).__name__}: {exc}（守护继续）", quiet=True)
    return None


def _tray_update(state: str, tip: str) -> None:
    if not _TRAY:
        return
    try:
        _TRAY.set_state(state)
        _TRAY.set_tooltip(tip)
    except Exception:
        pass


def _handle_tray_action(cfg: dict, act: int | None) -> None:
    global _WANT_EXIT, _FORCE_CHECK
    if not act:
        return
    if act == MENU_SETTINGS:
        log("  → 托盘：打开设置窗口")
        _open_settings()
    elif act == MENU_LOG:
        open_target = LOG_DIR / f"auto_login_{datetime.now():%Y%m%d}.log"
        _open_path(open_target if open_target.exists() else LOG_DIR)
    elif act == MENU_DIR:
        _open_path(APP_DIR)
    elif act == MENU_CLIENT:
        ok, msg = start_client(cfg)
        log(f"  → 托盘：{'已启动' if ok else '启动失败'} Dr.COM 客户端（{msg}）")
    elif act == MENU_CHECK:
        _FORCE_CHECK = True
        log("  → 托盘：收到「立即检测 / 重连」")
    elif act == MENU_EXIT:
        _WANT_EXIT = True
        log("  → 托盘：收到「退出守护」，正在停止后台")


def _poll_control_flags() -> bool:
    """读 GUI 留下的指令文件：立即检测 / 优雅退出。返回 True 表示要求马上检测。

    用文件而不是窗口消息，是因为计划任务以管理员身份跑守护，
    普通权限的界面既杀不掉它、也不该为了点个按钮弹一次 UAC。
    """
    global _WANT_EXIT, _FORCE_CHECK
    forced = False
    try:
        if STOP_FLAG.exists():
            STOP_FLAG.unlink()
            _WANT_EXIT = True
    except OSError:
        pass
    try:
        if CHECK_FLAG.exists():
            CHECK_FLAG.unlink()
            _FORCE_CHECK = True
            forced = True
    except OSError:
        pass
    return forced


def _tray_sleep(seconds: float, cfg: dict) -> None:
    """睡眠期间保持托盘可点（否则菜单点了没反应）。"""
    end = time.time() + seconds
    tick = 0
    while time.time() < end:
        if _TRAY:
            _TRAY.pump()
            act = _TRAY.take_action()
            if act:
                _handle_tray_action(cfg, act)
                if _WANT_EXIT:
                    return
        tick += 1
        if tick % 5 == 0:          # 每 0.5 秒看一次界面留下的指令
            if _poll_control_flags():
                return             # 界面点了“立即检测”，别等满这一轮
            if _WANT_EXIT:
                log("按设置界面的要求退出守护")
                return
        time.sleep(0.1)


def _reload_toggles(cfg: dict) -> None:
    """每轮重读几个开关，让 GUI 里一改就生效（不用重启守护）。"""
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return
    for key in ("enabled", "tray_icon", "check_interval", "fail_threshold",
                "auto_confirm_dialog", "client_guard", "client_exe",
                "client_exe_fallbacks"):
        if key in data:
            cfg[key] = data[key]


def write_status(info: dict) -> None:
    """把当前状态写到 logs/status.json，给设置界面读（避免 GUI 自己发探测包）。"""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        payload = dict(info)
        payload["pid"] = os.getpid()
        payload["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        STATUS_PATH.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


# ----------------------------------------------------------------------------- 客户端守护
def is_elevated() -> bool:
    """当前进程是否已提权（DrClient.exe 的清单是 requireAdministrator，管它必须有管理员权限）。"""
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


CLIENT_PROCS = ("drmain.exe", "drclient.exe")


def _running(names: tuple[str, ...]) -> set[str]:
    """返回 names 里当前确实在运行的进程名（小写）。"""
    try:
        out = run_hidden(["tasklist", "/NH", "/FO", "CSV"], timeout=20)
        text = (out.stdout or b"").decode("mbcs", "replace").lower()
        return {n for n in names if n in text}
    except Exception:
        return set()


# ----------------------------------------------------------------------------- 客户端路径探测
# 不同学校、不同版本的 Dr.COM 装在哪都有可能：C:\Drcom、Program Files\Drcom、
# 甚至 D:\、E:\ 下的某个目录。这里用三条线索找：正在跑的进程 -> 注册表 -> 常见目录遍历。
CLIENT_NAMES = ("drmain.exe", "drclient.exe", "drcomclient.exe")
CLIENT_HINTS = ("drcom", "dr.com", "城市热点", "drcomclient", "drclient")

_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _setup_prototypes() -> None:
    """Win32 原型必须声明，否则 64 位句柄会被当 c_int 传而溢出。"""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    k.Process32FirstW.restype = wintypes.BOOL
    k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    k.Process32NextW.restype = wintypes.BOOL
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                             wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL


def _iter_process_paths() -> list[tuple[str, str]]:
    """返回 [(进程名小写, 完整路径)]，不弹任何控制台。"""
    result: list[tuple[str, str]] = []
    try:
        _setup_prototypes()
    except Exception:
        return result
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    snap = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return result
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            name = (entry.szExeFile or "").lower()
            if name in CLIENT_NAMES:
                h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, entry.th32ProcessID)
                if h:
                    try:
                        size = wintypes.DWORD(1024)
                        buf = ctypes.create_unicode_buffer(size.value)
                        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                            result.append((name, buf.value))
                    finally:
                        k32.CloseHandle(h)
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return result


def _registry_client_dirs() -> list[Path]:
    """卸载信息 / 开机启动项里带 drcom 字样的路径。"""
    try:
        import winreg
    except ImportError:
        return []
    dirs: list[Path] = []
    uninstall = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, path in uninstall:
        try:
            with winreg.OpenKey(hive, path) as root:
                for i in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, i)) as sub:
                            try:
                                name = str(winreg.QueryValueEx(sub, "DisplayName")[0]).lower()
                            except OSError:
                                continue
                            if not any(h in name for h in CLIENT_HINTS):
                                continue
                            for value in ("InstallLocation", "DisplayIcon", "UninstallString"):
                                try:
                                    raw = str(winreg.QueryValueEx(sub, value)[0]).strip()
                                except OSError:
                                    continue
                                candidate = raw.strip('"').split('"')[0].split(" -")[0]
                                p = Path(candidate)
                                if p.suffix.lower() in (".exe", ".ico"):
                                    p = p.parent
                                if p.is_dir():
                                    dirs.append(p)
                    except OSError:
                        continue
        except OSError:
            continue

    for hive, path in ((winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run"),
                       (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run"),
                       (winreg.HKEY_LOCAL_MACHINE,
                        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run")):
        try:
            with winreg.OpenKey(hive, path) as root:
                for i in range(winreg.QueryInfoKey(root)[1]):
                    try:
                        name, data, _ = winreg.EnumValue(root, i)
                    except OSError:
                        continue
                    blob = f"{name} {data}".lower()
                    if not any(h in blob for h in CLIENT_HINTS):
                        continue
                    raw = str(data).strip().strip('"')
                    p = Path(raw.split('"')[0].split(" -")[0])
                    if p.suffix.lower() == ".exe":
                        p = p.parent
                    if p.is_dir():
                        dirs.append(p)
        except OSError:
            continue
    return dirs


def _common_client_roots() -> list[Path]:
    roots: list[Path] = []
    env = os.environ
    for key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "LOCALAPPDATA"):
        base = env.get(key)
        if base:
            for sub in ("Drcom", "Dr.COM", "DrCom", "城市热点", "DrcomClient"):
                roots.append(Path(base) / sub)
    for letter in "CDEFG":
        for sub in ("Drcom", "Dr.COM", "DrCom", "Program Files/Drcom",
                    "Program Files (x86)/Drcom"):
            roots.append(Path(f"{letter}:/") / sub)
    return roots


def _scan_for_client(root: Path, depth: int = 3) -> list[Path]:
    """在 root 下按层找 DrMain.exe / DrClient.exe，最多下探 depth 层。"""
    found: list[Path] = []
    if not root.is_dir():
        return found
    frontier = [(root, 0)]
    while frontier:
        cur, level = frontier.pop(0)
        try:
            for item in cur.iterdir():
                try:
                    if item.is_file():
                        if item.name.lower() in CLIENT_NAMES:
                            found.append(item)
                    elif item.is_dir() and level < depth:
                        frontier.append((item, level + 1))
                except OSError:
                    continue
        except OSError:
            continue
    return found


_CLIENT_CACHE: tuple[str, str] | None = None


def discover_client(force: bool = False) -> tuple[str, str]:
    """找 Dr.COM 客户端启动入口，返回 (路径, 来源说明)。找不到返回 ("", "")。

    优先级：正在运行的进程 > 注册表登记的安装目录 > 常见目录遍历。
    优先 DrMain.exe（requireAdministrator 的主控进程），其次 DrClient.exe。
    """
    global _CLIENT_CACHE
    if _CLIENT_CACHE is not None and not force:
        return _CLIENT_CACHE

    best: dict[str, str] = {}   # 小写名 -> (路径, 来源)

    for name, path in _iter_process_paths():
        p = Path(path)
        if p.exists():
            best.setdefault(name, (str(p), "正在运行的进程"))

    dirs = _registry_client_dirs() + _common_client_roots()
    seen_dirs: set[str] = set()
    for d in dirs:
        key = str(d).lower()
        if key in seen_dirs or not d.is_dir():
            continue
        seen_dirs.add(key)
        for exe in _scan_for_client(d):
            best.setdefault(exe.name.lower(), (str(exe), f"扫描 {d}"))

    for name in CLIENT_NAMES:
        if name in best:
            path, src = best[name]
            _CLIENT_CACHE = (path, src)
            return _CLIENT_CACHE

    _CLIENT_CACHE = ("", "")
    return _CLIENT_CACHE


def ensure_client_path(cfg: dict, *, save: bool = True, force: bool = False) -> str:
    """配置里的路径能用就原样返回；不能用就自动探测并写回 config.json。"""
    cur = str(cfg.get("client_exe") or "").strip()
    if cur and Path(cur).exists():
        return cur

    found, src = discover_client(force=force)
    if not found:
        return cur

    cfg["client_exe"] = found
    folder = Path(found).parent
    fallbacks = [str(exe) for exe in _scan_for_client(folder, depth=0)
                 if exe.name.lower() != Path(found).name.lower()]
    if fallbacks:
        cfg["client_exe_fallbacks"] = fallbacks
    log(f"  → 自动找到 Dr.COM 客户端：{found}（{src}）", quiet=True)
    if save:
        try:
            save_config(cfg)
        except Exception:
            pass
    return found


def save_config(cfg: dict) -> None:
    """把配置写回 config.json（保留用户其它字段）。"""
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        log(f"  ! 写配置失败：{exc}", quiet=True)


def client_state() -> str:
    """ok = 主控 DrMain + 认证进程 DrClient 都在；partial = 只剩一部分；none = 都没跑。"""
    got = _running(CLIENT_PROCS)
    if len(got) == len(CLIENT_PROCS):
        return "ok"
    return "partial" if got else "none"


def client_running() -> bool:
    return client_state() == "ok"


def kill_client() -> tuple[bool, str]:
    """结束整个客户端栈。注意：DrMain/DrClient 都需要管理员权限。"""
    if client_state() == "none":
        return True, "客户端本来就没在运行"
    for name in ("DrClient.exe", "DrMain.exe", "DrUpdate.exe", "DrTray.exe"):
        try:
            run_hidden(["taskkill", "/F", "/IM", name], timeout=20)
        except Exception:
            pass
    time.sleep(1.2)
    if client_state() != "none":
        return False, "无权结束 Dr.COM 客户端进程（需管理员权限运行本工具）"
    return True, "已结束 Dr.COM 客户端"


def start_client(cfg: dict) -> tuple[bool, str]:
    """按 client_exe -> client_exe_fallbacks 顺序启动，并在 3 秒后确认进程真的活着。

    关键：必须先启 DrMain.exe（它是 requireAdministrator 的主控进程，负责拉起
    DrClient 并完成认证）。单独启 DrClient.exe 是孤儿进程，不会认证。
    """
    candidates = [cfg.get("client_exe") or ""]
    candidates += list(cfg.get("client_exe_fallbacks") or [])
    # 一个都不存在时，现场再找一遍（换电脑、客户端换目录都能自愈）
    if not any(Path(c).exists() for c in candidates if c):
        found = ensure_client_path(cfg, force=True)
        if found:
            candidates = [found] + [str(x) for x in _scan_for_client(Path(found).parent, 0)
                                     if str(x).lower() != found.lower()]
            candidates += list(cfg.get("client_exe_fallbacks") or [])

    errors: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        if not raw:
            continue
        exe = Path(raw)
        key = str(exe).lower()
        if key in seen:
            continue
        seen.add(key)
        if not exe.exists():
            errors.append(f"{exe.name} 不存在")
            continue

        try:
            flags = 0
            if os.name == "nt":
                flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                )
            subprocess.Popen(
                [str(exe)], cwd=str(exe.parent), close_fds=True, creationflags=flags,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            code = getattr(exc, "winerror", 0)
            if code in (740, 5):
                errors.append(f"{exe.name} 需要管理员权限")
            else:
                errors.append(f"{exe.name} 启动失败({code or exc})")
            continue
        except Exception as exc:
            errors.append(f"{exe.name} 启动失败({exc})")
            continue

        # 等 3 秒看它是不是立刻退出了（DrClient 单启时会这样）
        for _ in range(6):
            time.sleep(0.5)
            if _running(CLIENT_PROCS + ("drtray.exe",)):
                return True, f"已启动 {exe.name}"
        errors.append(f"{exe.name} 启动后立即退出")

    if errors and all("管理员权限" in e for e in errors):
        return False, "需要管理员权限（UAC 740），请用「启动守护-管理员.bat」或提权的计划任务"
    return False, "；".join(errors) or "没有可用的客户端启动入口"


_CLIENT_LAST_RESTART = 0.0
_EPISODE_RESTARTS = 0  # 本轮掉线期间已重启次数，恢复在线后清零

GUARD_TEXT = {
    "skip": "配置里已关闭客户端守护",
    "ok": "客户端运行正常",
    "cooldown": "重启冷却中",
    "started": "已启动 Dr.COM 客户端",
    "restarted": "已重启 Dr.COM 客户端",
    "no-perm": "缺少管理员权限（请用「启动守护-管理员.bat」）",
    "start-failed": "启动客户端失败",
    "restart-failed": "重启客户端失败",
    "give-up": "本轮重启次数已达上限，等网络恢复后自动复位",
}


def _reset_episode() -> None:
    global _EPISODE_RESTARTS
    _EPISODE_RESTARTS = 0


def client_guard(cfg: dict, *, online: bool, force: bool = False) -> str:
    """保证 DrClient 在跑；掉线时按冷却时间重启它，让它自己完成私有协议认证。

    返回：skip / ok / cooldown / started / restarted / no-perm / start-failed
          / restart-failed / give-up
    """
    global _CLIENT_LAST_RESTART, _EPISODE_RESTARTS
    if not cfg.get("client_guard", True):
        return "skip"

    if online:
        _reset_episode()
        # 在线时绝不折腾客户端：DrClient 认证完成后自己退出是正常现象，
        # 之前只看进程是否齐全，导致网络明明通着还被每 25 秒重启一次客户端。
        return "ok"

    state = client_state()
    if state != "ok":
        if state == "partial" and is_elevated():
            log("  → 客户端进程不完整（只剩一部分），先清掉残留再启动……", quiet=True)
            kill_client()
        ok, msg = start_client(cfg)
        where = {"none": "客户端没运行", "partial": "客户端进程不完整", "ok": ""}[state]
        log(f"  → {where}，{'正在启动' if ok else '启动失败'}：{msg}", quiet=True)
        _CLIENT_LAST_RESTART = time.time()
        if ok:
            _EPISODE_RESTARTS += 1
            return "started"
        return "no-perm" if "权限" in msg else "start-failed"

    if online and not force:
        return "ok"

    cooldown = float(cfg.get("client_restart_cooldown", 150))
    if time.time() - _CLIENT_LAST_RESTART < cooldown:
        return "cooldown"

    cap = int(cfg.get("client_restart_max", 3))
    if _EPISODE_RESTARTS >= cap:
        return "give-up"

    if not is_elevated():
        log("  ! 当前非管理员权限，无法重启 DrClient", quiet=True)
        log("    请用「启动守护-管理员.bat」启动，或安装 install_task.ps1（最高权限任务）", quiet=True)
        return "no-perm"

    log(f"  → 重启 Dr.COM 客户端（掉线恢复，第 {_EPISODE_RESTARTS + 1}/{cap} 次）……", quiet=True)
    ok, msg = kill_client()
    if not ok:
        log(f"  ! {msg}", quiet=True)
        return "no-perm"
    time.sleep(1.5)
    ok, msg = start_client(cfg)
    _CLIENT_LAST_RESTART = time.time()
    _EPISODE_RESTARTS += 1
    log(f"  → {msg}", quiet=True)
    return "restarted" if ok else "restart-failed"


# ----------------------------------------------------------------------------- 状态展示
def print_status(cfg: dict) -> State:
    st = check_state(cfg)
    print("=" * 62)
    print(f" JXUST Dr.COM 自动登录 v{VERSION}    {_now()}")
    print("=" * 62)
    print(f" 网络状态   : {'在线 ✅' if st.online else '离线 ❌'}   ({st.detail})")
    print(f" TCP 探测   : {'通' if st.tcp_ok else '不通'}")
    print(f" HTTP 判定  : {st.http_verdict}")
    print(f" 网关       : {cfg.get('gateway')}")
    print(f" 账号       : {cfg.get('username') or '（未填写）'}")
    print(f" 网页认证   : {'开启' if cfg.get('portal_login') else '关闭'}"
          f"    客户端守护: {'开启' if cfg.get('client_guard') else '关闭'}")
    client_tag = {"ok": "运行中（DrMain+DrClient）", "partial": "进程不完整 ⚠", "none": "未运行"}[client_state()]
    print(f" Dr.COM 客户端: {client_tag}")
    print(f" 本进程权限 : {'管理员 ✅（可重启客户端）' if is_elevated() else '普通用户 ⚠（网页认证可用，重启客户端需管理员）'}")
    dlg = find_dialog(str(cfg.get("dialog_title") or "网络选择"))
    print(f" 网络选择弹窗: {'正在显示 ⚠（守护会自动点确定）' if dlg else '未显示'}")
    print(f" 自动检测   : {'已开启 ▶' if cfg.get('enabled', True) else '已关闭 ⏸（守护空转，不检测不重连）'}")
    if not st.online:
        try:
            print(f" 门户探测   : {discover_portal(cfg)}")
        except Exception:
            pass
    print(f" 日志目录   : {LOG_DIR}")
    print("=" * 62)
    return st


# ----------------------------------------------------------------------------- 单实例锁
def acquire_lock() -> bool:
    try:
        if LOCK_PATH.exists():
            try:
                pid = int(LOCK_PATH.read_text(encoding="utf-8").strip() or "0")
            except Exception:
                pid = 0
            if pid and pid != os.getpid():
                try:
                    out = run_hidden(["tasklist", "/FI", f"PID eq {pid}", "/NH"], timeout=10)
                    if str(pid).encode() in (out.stdout or b""):
                        return False
                except Exception:
                    pass
        LOCK_PATH.write_text(str(os.getpid()), encoding="utf-8")
        return True
    except Exception:
        return True


def release_lock() -> None:
    try:
        if LOCK_PATH.exists() and LOCK_PATH.read_text(encoding="utf-8").strip() == str(os.getpid()):
            LOCK_PATH.unlink()
    except Exception:
        pass


# ----------------------------------------------------------------------------- 恢复流程
def try_recover(cfg: dict, *, force_client: bool = False) -> bool:
    """掉线后依次尝试：点掉网络选择弹窗 -> 网页认证 -> 客户端守护 -> 复检。"""
    if not cfg.get("enabled", True):
        log("自动检测开关已关闭，不做恢复")
        return False

    log("检测到离线，开始恢复……")

    # 0) 先看是不是卡在「网络选择」弹窗上（客户端在跑，就差人点一下确定）
    r = auto_confirm_network_dialog(cfg)
    if r.startswith("clicked"):
        log("  → 发现「网络选择」弹窗，已自动点「确定」，等待认证……")
        if wait_for_online(cfg, note="等待认证"):
            log("  ✔ 已恢复在线（点掉弹窗后认证完成）")
            _reset_episode()
            return True
        log("  点了确定但还没上线，继续走下面的流程")

    if cfg.get("portal_login", True):
        ok, msg = portal_login(cfg)
        log(("  ✔ 网页认证：%s" if ok else "  ✘ 网页认证：%s") % msg)
        if ok:
            if wait_for_online(cfg, 20, note="等待门户认证"):
                log("  ✔ 已恢复在线（网页认证）")
                _reset_episode()
                return True
            log("  网页认证返回成功但网络仍不通，继续尝试客户端")
    else:
        log("  - 网页认证已关闭，直接走客户端守护")

    result = client_guard(cfg, online=False, force=force_client)
    if result in ("started", "restarted"):
        wait_s = int(cfg.get("auth_wait_seconds", 180))
        log(f"  → 客户端已{'启动' if result == 'started' else '重启'}，等待认证（最多 {wait_s} 秒）……")
        if wait_for_online(cfg):
            log("  ✔ 已恢复在线（Dr.COM 客户端）")
            _reset_episode()
            return True
        log("  ! 等待超时：客户端可能还在认证，守护会继续盯着，上线后自动打 ✔")
    elif result == "cooldown":
        log("  → 客户端重启冷却中，稍后再试")
    elif result == "give-up":
        log("  ! 本轮掉线已重启客户端多次仍未恢复，先暂停重启，等网络恢复后自动复位")
        log("    如果客户端停在登录框，可能需要你在客户端里勾上「记住密码 / 自动登录」")
    elif result == "no-perm":
        log("  ! 网页认证没成功，且当前没有管理员权限、无法重启客户端")
        log("    解决：用「启动守护-管理员.bat」启动，或安装 install_task.ps1")

    log("  ✘ 本轮恢复失败")
    return False


def watch(cfg: dict, *, once: bool = False) -> int:
    interval = max(5, int(cfg.get("check_interval", 20)))
    threshold = max(1, int(cfg.get("fail_threshold", 2)))

    if once:
        if not cfg.get("enabled", True):
            log("自动检测开关已关闭，跳过本轮检测")
            return 0
        st = check_state(cfg)
        if st.online:
            client_guard(cfg, online=True)
            log(f"在线，无需处理（{st.detail}）", quiet=True)
            return 0
        try_recover(cfg)
        return 0 if check_state(cfg).online else 1

    if not acquire_lock():
        print("已有守护进程在运行（.watch.lock），本次退出。")
        return 0

    log(f"守护启动：每 {interval}s 检测一次，连续 {threshold} 次失败判定掉线")
    ensure_client_path(cfg)          # 换了电脑/客户端换了目录也能自己找到
    tray = _tray_start(cfg)
    if tray:
        log("托盘图标已创建（右下角：绿=在线 红=掉线 灰=检测关闭）")
    fails = 0
    offline_cycles = 0
    last_online = True
    last_enabled: bool | None = None
    last_tray_try = time.time()
    try:
        while True:
            if _WANT_EXIT:
                log("按托盘菜单要求退出守护")
                break
            _reload_toggles(cfg)          # 让设置的改动即时生效，不必重启
            if _TRAY is None and time.time() - last_tray_try > 60:
                last_tray_try = time.time()
                if _tray_start(cfg):
                    log("托盘图标补建成功（右下角）")
                    _tray_update("online", "校园网守护：已接管")
            enabled = bool(cfg.get("enabled", True))
            if last_enabled is None or enabled != last_enabled:
                log("▶ 自动检测已开启，开始守护" if enabled else "⏸ 自动检测已关闭，守护空转（不检测、不重连）")
                last_enabled = enabled
            if not enabled:
                fails = 0
                _tray_update("paused", "校园网守护：检测开关已关闭\n在设置里打开即恢复工作")
                write_status({"online": None, "detail": "检测开关已关闭", "enabled": False})
                _tray_sleep(interval, cfg)
                continue

            st = check_state(cfg)
            forced = _FORCE_CHECK
            if forced:
                globals()["_FORCE_CHECK"] = False
                log("  → 托盘手动触发检测")

            if st.online:
                if forced:
                    log(f"  当前已在线，不需要重连（{st.detail}）")
                elif not last_online:
                    log(f"✔ 网络已恢复在线（{st.detail}）")
                last_online = True
                fails = 0
                offline_cycles = 0
                client_guard(cfg, online=True)
                _tray_update("online", f"校园网守护：在线 ✅\n{st.detail}")
                write_status({"online": True, "detail": st.detail, "enabled": True,
                              "client": client_state()})
            else:
                fails = threshold if forced else fails + 1
                if last_online or forced:
                    log(f"… 检测异常（{fails}/{threshold}）：{st.detail}")
                if fails >= threshold:
                    last_online = False
                    offline_cycles += 1
                    _tray_update("offline", f"校园网守护：掉线，正在重连…\n{st.detail}")
                    write_status({"online": False, "detail": "掉线，正在重连", "enabled": True})
                    try_recover(cfg, force_client=offline_cycles >= 2 or forced)
                    fails = 0
                    after = check_state(cfg)
                    if after.online:
                        _tray_update("online", f"校园网守护：在线 ✅\n{after.detail}")
                        write_status({"online": True, "detail": after.detail, "enabled": True,
                                      "client": client_state()})
                    else:
                        _tray_update("offline", f"校园网守护：重连未成功，继续重试\n{after.detail}")
                        write_status({"online": False, "detail": "重连未成功，继续重试",
                                      "enabled": True})
                else:
                    _tray_update("warn", f"校园网守护：检测异常 {fails}/{threshold}\n{st.detail}")
                    write_status({"online": False,
                                  "detail": f"检测异常 {fails}/{threshold}：{st.detail}",
                                  "enabled": True})
            _tray_sleep(interval, cfg)
    except KeyboardInterrupt:
        log("收到 Ctrl+C，守护退出")
        return 0
    finally:
        if _TRAY:
            _TRAY.destroy()
        release_lock()


# ----------------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    _setup_console()
    parser = argparse.ArgumentParser(
        description="江西理工大学（红旗校区）Dr.COM 校园网自动登录",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("command", nargs="?", default="status",
                        choices=["status", "login", "logout", "watch", "client"])
    parser.add_argument("--once", action="store_true", help="watch 只跑一轮")
    parser.add_argument("--dry-run", action="store_true", help="只探测不提交账号密码")
    parser.add_argument("--verbose", action="store_true", help="打印每个请求")
    args = parser.parse_args(argv)

    cfg = load_config()
    if args.verbose:
        cfg["verbose"] = True

    if args.command == "status":
        print_status(cfg)
        return 0

    if args.command == "login":
        st = check_state(cfg)
        if st.online:
            print(f"当前已在线（{st.detail}），无需登录。")
            client_guard(cfg, online=True)
            return 0
        ok, msg = portal_login(cfg, dry_run=args.dry_run)
        print(f"网页认证：{'成功' if ok else '未成功'} —— {msg}")
        if ok and not args.dry_run:
            for _ in range(6):
                time.sleep(2.5)
                if check_state(cfg).online:
                    print("✔ 已上线")
                    return 0
        if not args.dry_run and cfg.get("client_guard", True):
            res = client_guard(cfg, online=False, force=True)
            print(f"客户端守护：{GUARD_TEXT.get(res, res)}")
            if wait_for_online(cfg):
                print("✔ 已上线")
                return 0
        return 1

    if args.command == "logout":
        ok, msg = portal_logout(cfg)
        print(("✔ " if ok else "✘ ") + msg)
        return 0 if ok else 1

    if args.command == "client":
        st = check_state(cfg)
        state = client_state()
        tag = {"ok": "运行中（DrMain + DrClient）", "partial": "进程不完整 ⚠", "none": "未运行"}[state]
        print(f"客户端     : {tag}")
        print(f"网络状态   : {'在线' if st.online else '离线'}（{st.detail}）")
        print(f"本进程权限 : {'管理员' if is_elevated() else '普通用户（无法结束/启动客户端）'}")
        print(f"启动入口   : {cfg.get('client_exe')}")
        found, src = discover_client()
        if not Path(str(cfg.get('client_exe') or '')).exists():
            print(f"自动探测   : {found + '（' + src + '）' if found else '没找到 Dr.COM 客户端'}")
        elif found and found.lower() != str(cfg.get('client_exe')).lower():
            print(f"自动探测   : 另外发现 {found}（{src}）")
        if st.online and state == "ok":
            print("→ 一切正常，无需干预。")
        elif state == "none":
            print("→ 客户端没在跑；" + ("可用本工具启动。" if is_elevated() else "需管理员权限才能启动它。"))
        elif state == "partial":
            print("→ 客户端只剩部分进程，建议重启客户端。")
        else:
            print("→ 客户端在跑但网络离线，等守护进程处理（或手动在客户端点登录）。")
        return 0

    if args.command == "watch":
        return watch(cfg, once=args.once)

    return 0


if __name__ == "__main__":
    sys.exit(main())