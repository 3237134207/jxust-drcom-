# -*- coding: utf-8 -*-
"""江理校园网守护 —— 图形设置界面（tkinter，零第三方依赖）。

三个开关：
    1. 开启自动检测与重连   -> config.json 的 enabled
    2. 开机自动启动         -> 计划任务 JXUST-DrCom-AutoLogin（需要一次 UAC）
    3. 显示托盘图标         -> config.json 的 tray_icon

本文件同时是打包入口：带 watch/status 等参数时转交给 drcom.main()，
不带参数时打开设置窗口。
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import drcom
from drcom import APP_DIR, CONFIG_PATH, LOCK_PATH, LOG_DIR, STATUS_PATH, load_config, run_hidden

TASK_NAME = "JXUST-DrCom-AutoLogin"
IS_FROZEN = getattr(sys, "frozen", False)
SELF_EXE = Path(sys.executable).resolve()
APP_TITLE = "江理校园网守护 · 设置"


# ----------------------------------------------------------------------------- 系统交互
def _self_params(extra: str) -> str:
    """拼出"再次运行自己"的参数（打包前后都能用）。"""
    if IS_FROZEN:
        return extra
    return f'"{Path(__file__).resolve()}" {extra}'


def _run_self_elevated(extra: str) -> bool:
    """以管理员身份再跑一次自己（会弹一次 UAC）。"""
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", str(SELF_EXE), _self_params(extra), str(APP_DIR), 1
        )
        return int(rc) > 32
    except Exception:
        return False


def task_exists() -> bool:
    out = run_hidden(["schtasks", "/Query", "/TN", TASK_NAME], timeout=15, check=False)
    return out.returncode == 0


def task_state() -> str:
    if not task_exists():
        return "未安装"
    out = run_hidden(["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "LIST"], timeout=15)
    text = drcom._decode_out(out.stdout or b"")
    skip_labels = ("登录状态", "登录模式", "Logon Status", "Logon Mode")
    for line in text.splitlines():
        if ":" not in line:
            continue
        label, _, value = line.partition(":")
        label = label.strip()
        if label in skip_labels:
            continue
        # 中文版这个字段叫「模式」，英文版叫「Status」
        if label in ("状态", "Status", "模式", "Mode"):
            return value.strip()
    return "已安装"


def task_cmd(*args: str) -> bool:
    out = run_hidden(["schtasks", *args], timeout=30)
    return out.returncode == 0


def daemon_pid() -> int:
    try:
        pid = int(LOCK_PATH.read_text(encoding="utf-8").strip() or "0")
        if pid and Path(f"C:/Windows/System32/tasklist.exe").exists():
            r = run_hidden(["tasklist", "/FI", f"PID eq {pid}", "/NH"], timeout=10)
            if str(pid).encode() in (r.stdout or b""):
                return pid
    except Exception:
        pass
    return 0


def user_sid() -> str:
    try:
        out = run_hidden(["whoami", "/user"], timeout=10)
        text = drcom._decode_out(out.stdout or b"")
        for tok in reversed(text.split()):
            if tok.startswith("S-1-"):
                return tok
    except Exception:
        pass
    return ""


TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>江西理工大学红旗校区 Dr.COM 有线校园网自动重连守护</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{sid}</UserId>
      <Repetition>
        <Interval>PT15M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{sid}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>3</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>watch</Arguments>
      <WorkingDirectory>{workdir}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def install_task() -> tuple[bool, str]:
    """注册计划任务（调用方需已提权）。"""
    sid = user_sid()
    if not sid:
        return False, "取不到当前用户 SID（whoami /user 失败）"
    if IS_FROZEN:
        command, workdir = str(SELF_EXE), str(SELF_EXE.parent)
    else:
        command = str(drcom.APP_DIR / "JXUST-DrCom.exe")
        workdir = str(drcom.APP_DIR)
        if not Path(command).exists():
            command = str(SELF_EXE)
    xml = TASK_XML.format(sid=sid, command=command, workdir=workdir)
    tmp = Path(os.environ.get("TEMP", ".")) / "jxust_drcom_task.xml"
    tmp.write_text(xml, encoding="utf-16")
    out = run_hidden(["schtasks", "/Create", "/XML", str(tmp), "/TN", TASK_NAME, "/F"], timeout=40)
    text = drcom._decode_out((out.stdout or b"") + (out.stderr or b""))
    try:
        tmp.unlink()
    except Exception:
        pass
    if out.returncode != 0:
        return False, text.strip() or f"schtasks 返回 {out.returncode}"
    return True, "已注册计划任务"


def remove_task() -> tuple[bool, str]:
    out = run_hidden(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], timeout=30)
    text = drcom._decode_out((out.stdout or b"") + (out.stderr or b""))
    if out.returncode != 0 and "ERROR" not in text.upper() and "错误" not in text:
        return False, text.strip()
    return True, "已删除计划任务"


def kill_daemon() -> bool:
    """强行结束守护（调用方需已提权）。只杀锁文件里那个 PID，避免误杀设置窗口自己。"""
    pid = daemon_pid()
    if pid:
        run_hidden(["taskkill", "/F", "/PID", str(pid)], timeout=20)
    if task_exists():
        task_cmd("/End", "/TN", TASK_NAME)
    time.sleep(0.8)
    return not daemon_pid()


def save_config_patch(**kwargs) -> None:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
    except Exception:
        data = {}
    data.update(kwargs)
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def read_status() -> dict:
    try:
        return json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ----------------------------------------------------------------------------- 界面
class SettingsApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.cfg = load_config()
        root.title(APP_TITLE)
        root.geometry("520x540")
        root.minsize(520, 540)
        root.resizable(False, False)
        try:
            root.iconphoto(True, self._make_icon())
        except Exception:
            pass

        pad = {"padx": 18}
        title = ttk.Label(root, text="江西理工大学（红旗校区）Dr.COM 校园网守护",
                          font=("Microsoft YaHei UI", 11, "bold"))
        title.pack(anchor="w", pady=(16, 2), **pad)
        ttk.Label(root, text="有线校园网掉线自动重连 · 无窗口后台运行",
                  foreground="#6b7280").pack(anchor="w", **pad)

        # ---- 状态卡片
        card = ttk.LabelFrame(root, text=" 当前状态 ")
        card.pack(fill="x", pady=(12, 6), **pad)
        self.lbl_state = ttk.Label(card, text="读取中…", font=("Microsoft YaHei UI", 10, "bold"))
        self.lbl_state.pack(anchor="w", padx=12, pady=(8, 0))
        self.lbl_detail = ttk.Label(card, text="", foreground="#6b7280")
        self.lbl_detail.pack(anchor="w", padx=12)
        self.lbl_daemon = ttk.Label(card, text="", foreground="#6b7280")
        self.lbl_daemon.pack(anchor="w", padx=12, pady=(0, 8))

        # ---- 开关区
        box = ttk.LabelFrame(root, text=" 功能开关 ")
        box.pack(fill="x", pady=6, **pad)

        self.var_enabled = tk.BooleanVar(value=bool(self.cfg.get("enabled", True)))
        self.chk_enabled = ttk.Checkbutton(
            box, text="开启自动检测与重连（关掉后不检测、不重连，程序仍在后台）",
            variable=self.var_enabled, command=self.on_enabled)
        self.chk_enabled.pack(anchor="w", padx=12, pady=(10, 4))

        self.var_autostart = tk.BooleanVar(value=task_exists())
        self.chk_autostart = ttk.Checkbutton(
            box, text="开机自动启动（登录 Windows 时后台运行，最高权限）",
            variable=self.var_autostart, command=self.on_autostart)
        self.chk_autostart.pack(anchor="w", padx=12, pady=4)

        self.var_tray = tk.BooleanVar(value=bool(self.cfg.get("tray_icon", True)))
        self.chk_tray = ttk.Checkbutton(
            box, text="显示托盘图标（右下角状态点，可右键操作）",
            variable=self.var_tray, command=self.on_tray)
        self.chk_tray.pack(anchor="w", padx=12, pady=(4, 12))

        # ---- 客户端路径
        cbox = ttk.LabelFrame(root, text=" Dr.COM 客户端 ")
        cbox.pack(fill="x", pady=6, **pad)
        self.lbl_client = ttk.Label(cbox, text="检测中…", wraplength=440,
                                    justify="left", foreground="#374151")
        self.lbl_client.pack(anchor="w", padx=12, pady=(8, 2))
        cbtns = ttk.Frame(cbox)
        cbtns.pack(anchor="w", padx=8, pady=(0, 10))
        ttk.Button(cbtns, text="自动检测", command=self.do_detect_client).pack(side="left")
        ttk.Button(cbtns, text="手动选择…", command=self.do_pick_client).pack(side="left", padx=6)

        # ---- 按钮区
        btns = ttk.Frame(root)
        btns.pack(fill="x", pady=(6, 4), **pad)
        ttk.Button(btns, text="立即检测", command=self.do_check).pack(side="left")
        ttk.Button(btns, text="重启守护", command=self.do_restart).pack(side="left", padx=6)
        ttk.Button(btns, text="停止守护", command=self.do_stop).pack(side="left")
        ttk.Button(btns, text="打开日志", command=self.open_log).pack(side="right")

        self.lbl_hint = ttk.Label(root, text="", foreground="#0b7a0b")
        self.lbl_hint.pack(anchor="w", pady=(2, 0), **pad)
        ttk.Label(root, text=f"程序目录：{APP_DIR}", foreground="#9ca3af").pack(
            anchor="w", side="bottom", pady=(0, 8), **pad)

        self.refresh()

    # ---- 小图标（和托盘同色系）
    def _make_icon(self):
        img = tk.PhotoImage(width=32, height=32)
        img.put("#3fb950", to=(4, 4, 28, 28))
        return img

    def hint(self, text: str) -> None:
        self.lbl_hint.config(text=text)
        self.root.after(4000, lambda: self.lbl_hint.config(text=""))

    # ---- 状态刷新
    def refresh(self) -> None:
        st = read_status()
        pid = daemon_pid()
        running = bool(pid)

        if not self.var_enabled.get():
            self.lbl_state.config(text="⏸ 自动检测已关闭", foreground="#9ca3af")
            detail = "程序在后台空转，不会检测也不会重连"
        elif not running:
            self.lbl_state.config(text="⏹ 守护未运行", foreground="#d97706")
            detail = "勾选「开机自动启动」或点「重启守护」"
        elif st.get("online") is True:
            self.lbl_state.config(text="● 在线 ✅", foreground="#0b7a0b")
            detail = st.get("detail", "")
        elif st.get("online") is False:
            self.lbl_state.config(text="● 掉线 / 重连中", foreground="#c1121f")
            detail = st.get("detail", "")
        else:
            self.lbl_state.config(text="● 运行中", foreground="#0b7a0b")
            detail = "等待首次检测…"

        self.lbl_detail.config(text=detail or "")
        self.refresh_client_row()
        stamp = st.get("updated", "")
        self.lbl_daemon.config(
            text=f"守护进程：{'运行中 PID ' + str(pid) if running else '未运行'}"
                 f"　计划任务：{task_state()}"
                 + (f"　更新于 {stamp.split()[-1]}" if stamp else "")
        )
        self.chk_autostart.config(text="开机自动启动（登录 Windows 时后台运行，最高权限）")
        if not getattr(self, "_autostart_pending", False):
            if self.var_autostart.get() != task_exists():
                self.var_autostart.set(task_exists())
        self.root.after(2000, self.refresh)

    # ---- 开关回调
    def on_enabled(self) -> None:
        val = bool(self.var_enabled.get())
        save_config_patch(enabled=val)
        self.hint("已开启自动检测，约 20 秒内生效" if val else "已关闭自动检测（守护仍在后台，只是不再检测）")
        self.refresh()

    def on_tray(self) -> None:
        val = bool(self.var_tray.get())
        save_config_patch(tray_icon=val)
        self.hint("托盘图标开关已保存，正在重启守护以生效…")
        self.restart_daemon()

    def on_autostart(self) -> None:
        want = bool(self.var_autostart.get())
        has = task_exists()
        if want and not has:
            self._autostart_pending = True
            if not self.do_elevated("--install-task", "注册开机自启需要管理员权限，请在弹窗里点「是」"):
                self._autostart_pending = False
                self.var_autostart.set(False)
                return
            self.hint("已请求管理员权限，正在注册计划任务…")
            self.root.after(2500, self.after_autostart, want)
        elif not want and has:
            self._autostart_pending = True
            if not self.do_elevated("--remove-task", "取消开机自启需要管理员权限，请在弹窗里点「是」"):
                self._autostart_pending = False
                self.var_autostart.set(True)
                return
            self.hint("已请求管理员权限，正在删除计划任务…")
            self.root.after(2500, self.after_autostart, want)

    def after_autostart(self, want: bool) -> None:
        self._autostart_pending = False
        ok = task_exists() == want
        self.var_autostart.set(task_exists())
        if ok:
            self.hint("开机自启已开启，守护已启动" if want else "已取消开机自启")
            if want:
                self.restart_daemon()
        else:
            messagebox.showwarning(APP_TITLE, "计划任务没有变化，可能被安全软件拦了，或 UAC 没点「是」。")
        self.refresh()

    def do_elevated(self, arg: str, why: str) -> bool:
        if messagebox.askokcancel(APP_TITLE, why):
            return _run_self_elevated(arg)
        return False

    # ---- 按钮回调
    def refresh_client_row(self) -> None:
        """显示当前客户端路径；配的那条不存在就现找一次。"""
        cfg = load_config()
        cur = str(cfg.get("client_exe") or "")
        if cur and Path(cur).exists():
            self.lbl_client.config(text=f"启动入口：{cur}", foreground="#374151")
            return
        found, src = drcom.discover_client()
        if found:
            self.lbl_client.config(
                text=f"配置的路径不存在，已自动找到：\n{found}（{src}）\n点「自动检测」写入配置",
                foreground="#b45309")
        else:
            self.lbl_client.config(
                text=f"没找到 Dr.COM 客户端（配置：{cur or '空'}）\n"
                     f"点「手动选择…」指定 DrMain.exe", foreground="#b91c1c")

    def do_detect_client(self) -> None:
        cfg = load_config()
        drcom.discover_client(force=True)
        found = drcom.ensure_client_path(cfg, save=True, force=True)
        if found:
            fallbacks = cfg.get("client_exe_fallbacks") or []
            save_config_patch(client_exe=found, client_exe_fallbacks=fallbacks)
            self.hint(f"已写入客户端路径：{Path(found).name}")
        else:
            self.hint("没找到，试试点「手动选择…」")
        self.refresh_client_row()

    def do_pick_client(self) -> None:
        from tkinter import filedialog
        cfg = load_config()
        start = str(Path(cfg.get("client_exe") or "").parent)
        picked = filedialog.askopenfilename(
            title="选择 Dr.COM 启动程序（DrMain.exe）",
            initialdir=start if Path(start).is_dir() else None,
            filetypes=[("可执行程序", "*.exe"), ("所有文件", "*.*")])
        if not picked:
            return
        exe = Path(picked)
        fallbacks = [str(p) for p in drcom._scan_for_client(exe.parent, depth=0)
                     if p.name.lower() != exe.name.lower()]
        save_config_patch(client_exe=str(exe), client_exe_fallbacks=fallbacks)
        self.hint(f"已保存：{exe.name}")
        self.refresh_client_row()

    def do_check(self) -> None:
        """让守护立刻检测一次：写一个指令文件，守护 0.5 秒内就会看到。"""
        pid = daemon_pid()
        if not pid:
            self.hint("守护没在运行，先点「重启守护」")
            return
        try:
            drcom.CHECK_FLAG.write_text(str(time.time()), encoding="utf-8")
            self.hint("已通知守护立即检测，几秒后看托盘颜色/上方状态")
        except Exception as exc:
            self.hint(f"通知失败：{exc}")

    def _stop_daemon(self, wait: float = 8.0) -> bool:
        """请守护自己退出（写 .stop_now），它退出时会释放锁、删掉托盘图标。"""
        pid = daemon_pid()
        if pid:
            try:
                drcom.STOP_FLAG.write_text(str(time.time()), encoding="utf-8")
            except Exception:
                pass
            end = time.time() + wait
            while time.time() < end:
                if not daemon_pid():
                    break
                self.root.update()
                time.sleep(0.3)
        if task_exists():
            # 进程退了，计划任务实例可能还是 Running；不等它收尾直接 /Run
            # 会被 MultipleInstancesPolicy=IgnoreNew 吃掉。
            task_cmd("/End", "/TN", TASK_NAME)
        if daemon_pid():
            # 守护是最高权限跑的，普通权限的任务管理器/命令行结束不了它
            self.hint("守护权限较高，正在请求管理员权限结束它…")
            _run_self_elevated("--kill-daemon")
            for _ in range(15):
                self.root.update()
                time.sleep(0.4)
                if not daemon_pid():
                    break
        return not daemon_pid()

    def _start_daemon(self, tries: int = 8) -> bool:
        """启动计划任务，并确认守护真的起来了。"""
        if not task_exists():
            return False
        for _ in range(tries):
            task_cmd("/Run", "/TN", TASK_NAME)
            for _ in range(8):            # 每次最多等 2.4 秒
                self.root.update()
                time.sleep(0.3)
                if daemon_pid():
                    return True
        return False

    def restart_daemon(self) -> None:
        if not task_exists():
            self.hint("没有计划任务，无法后台启动；请先打开「开机自动启动」")
            return
        self._stop_daemon()
        ok = self._start_daemon()
        self.hint("已重启守护" if ok else "守护没能起来，点「打开日志」看看原因")
        self.root.after(2500, self.refresh)

    def do_restart(self) -> None:
        if not task_exists():
            if not messagebox.askokcancel(
                    APP_TITLE, "还没装开机自启，无法用计划任务启动守护。\n要现在开启「开机自动启动」吗？"):
                return
            self.var_autostart.set(True)
            self.on_autostart()
            return
        self.restart_daemon()

    def do_stop(self) -> None:
        if not messagebox.askokcancel(APP_TITLE, "停止后就不再自动重连了，直到你再次启动。继续？"):
            return
        ok = self._stop_daemon()
        self.hint("守护已停止" if ok else "没能确认退出，可能还需要在任务管理器里结束 JXUST-DrCom.exe")
        self.refresh()

    def open_log(self) -> None:
        from datetime import datetime
        target = LOG_DIR / f"auto_login_{datetime.now():%Y%m%d}.log"
        try:
            os.startfile(str(target if target.exists() else LOG_DIR))
        except Exception as exc:
            messagebox.showwarning(APP_TITLE, f"打不开：{exc}")


def run_gui() -> int:
    root = tk.Tk()
    try:
        root.call("tk", "scaling", 1.25)
    except Exception:
        pass
    SettingsApp(root)
    root.mainloop()
    return 0


def main() -> int:
    args = sys.argv[1:]
    if args and args[0] in ("watch", "status", "login", "logout", "client"):
        return drcom.main(args)
    if "--install-task" in args:
        ok, msg = install_task()
        if not ok:
            try:
                messagebox.showerror(APP_TITLE, f"注册开机自启失败：\n{msg}")
            except Exception:
                pass
        return 0 if ok else 1
    if "--remove-task" in args:
        ok, msg = remove_task()
        if not ok:
            try:
                messagebox.showerror(APP_TITLE, f"取消开机自启失败：\n{msg}")
            except Exception:
                pass
        return 0 if ok else 1
    if "--kill-daemon" in args:
        return 0 if kill_daemon() else 1
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())