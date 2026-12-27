# JXUST Dr.COM 校园网守护

江西理工大学（红旗校区）Dr.COM 有线校园网 **掉线自动重连**工具，带图形设置界面和右下角托盘状态点。

只做一件事：盯着有线网络，一旦判定掉线就重启 Dr.COM 客户端、自动点掉它弹出的「网络选择」框，
直到认证成功。**不保存学号密码**——登录完全交给客户端自己的「记住密码」。

![设置界面](docs/screenshot.png)

![托盘](docs/tray.png)

## 特性

- **三个开关，界面里点**：开启自动检测 / 开机自动启动 / 显示托盘图标
- **自动找客户端**：注册表安装信息 → 正在运行的进程 → 常见目录遍历，三条线索定位 `DrMain.exe`，
  换电脑、客户端换目录都不用改配置（找不到还能手动选）
- **无窗口后台运行**：登录 Windows 自动启动，计划任务以最高权限跑，不弹任何控制台
- **托盘状态点**：绿=在线 红=掉线重连中 黄=检测异常 灰=检测关闭；单击/双击打开设置，右键有菜单
- **自动点「网络选择」**：客户端重启后会弹下拉框，不点「确定」认证就一直卡着，这里会自动选中并确认
- **零第三方依赖**：只用 Python 标准库（ctypes 画图标、tkinter 做界面）

## 适用性说明（先看这段）

这不是通用工具，是**针对一所学校的实测实现**。代码里写死了这些前提：

| 前提 | 值 |
| --- | --- |
| 网段 / 网关 | `172.22.0.0/17` / `172.22.0.1`（`Server: DrcomServer1.6`） |
| 网页认证门户 | `http://172.22.255.35` |
| 客户端路径 | 默认 `C:\Drcom\DrUpdateClient\DrMain.exe`，**不存在时自动探测**（注册表/进程/常见目录） |
| 客户端弹窗 | 标题含「网络选择」，按钮「确定」，下拉项「校园电信」 |

其它学校的 Dr.COM 客户端弹窗标题、门户地址、安装路径都不一样。路径已经能自动找，但
**弹窗的控件结构是硬编码识别的**，换学校很可能需要调 `drcom.py` 里的 `auto_confirm_network_dialog`。

如果不是这所学校，这个仓库的价值更多是**参考实现**：怎么用 ctypes 做 Win11 托盘图标、
怎么识别并点击原生/自绘对话框、怎么在 pythonw/exe 下不闪黑窗、怎么判断真实在线状态。

## 快速开始

1. 下载 [Releases](../../releases) 里的 `JXUST-DrCom.exe`
2. 放到一个固定目录（例如 `D:\Tools\JXUST-DrCom\`），**和 `config.json` 放一起**
3. 确认 Dr.COM 客户端勾了「记住密码 / 自动登录」，手动登录一次成功
4. 双击 `JXUST-DrCom.exe` → 勾上「开机自动启动」（弹一次 UAC，点「是」）

之后就不用管了：登录 Windows 会自动在后台起守护，右下角有一个绿点。

> **第一次运行会自动生成 `config.json`**；想自定义就先复制 `config.example.json` 改名。

### 客户端路径自动探测

界面里有一行「Dr.COM 客户端」显示当前启动入口，旁边有 `自动检测` / `手动选择…`。

探测顺序（`drcom.discover_client()`）：

1. **正在运行的进程**——`DrMain.exe` / `DrClient.exe` 的完整路径（Toolhelp 快照 + `QueryFullProcessImageNameW`）
2. **注册表**——`Uninstall` 项里名称含 drcom / 城市热点 的 `InstallLocation`、`DisplayIcon`、
   `UninstallString`，以及 `Run` 启动项
3. **常见目录**——各盘符下的 `Drcom`、`Program Files\Drcom`、`Program Files (x86)\Drcom`、`城市热点`，
   往下找 3 层

优先级：`DrMain.exe` > `DrClient.exe`（前者是主控，单启后者是孤儿进程）。
配置里的路径不存在时，守护进程启动和每次重连前都会重新探测并写回 `config.json`，
日志里会留一行 `→ 自动找到 Dr.COM 客户端：…（来源）`。

## 界面

```
当前状态    ● 在线 ✅ / HTTP 204 正常
            守护进程：运行中 PID 1234   计划任务：正在运行   更新于 09:57:13
功能开关    ☑ 开启自动检测与重连
            ☑ 开机自动启动（登录 Windows 时后台运行，最高权限）
            ☑ 显示托盘图标
按钮        立即检测   重启守护   停止守护                    打开日志
```

| 开关 | 配置项 | 说明 |
| --- | --- | --- |
| 开启自动检测与重连 | `enabled` | 关掉后进程仍在后台，但不检测不重连（托盘变灰）。改完约 20 秒生效，不用重启 |
| 开机自动启动 | 计划任务 `JXUST-DrCom-AutoLogin` | 注册：登录即启动 + 每 15 分钟兜底重拉 + Highest 权限；取消：删除任务。勾选后弹一次 UAC，点「是」；状态以计划任务为准，界面每 2 秒校准一次 |
| 显示托盘图标 | `tray_icon` | 改动后自动重启守护生效 |

关掉设置窗口**不会**停止守护（它是独立后台进程）。

### 托盘图标怎么用

- **单击 / 双击**图标 = 打开设置窗口
- **右键** → `打开设置窗口…` / `立即检测 / 重连` / `打开今日日志` / `打开程序目录` /
  `打开 Dr.COM 客户端` / `退出守护（停止后台）`

设置窗口里点「停止守护」也能停，但守护是以**最高权限**跑的，普通权限的**任务管理器结束不掉**它
（在任务管理器里点「结束任务」会提示拒绝访问，这是 Windows 的权限机制，不是程序卡死）。
要停就用上面两个入口：托盘右键「退出守护」，或设置窗口的「停止守护」——它们走文件信号
（`.stop_now`），不需要管理员权限；窗口若发现守护还在，会再弹一次 UAC 强制结束。
如果你一定要在任务管理器里动手：任务管理器 → 详细信息 → 找到 `JXUST-DrCom.exe` →
右键「结束进程树」，或者先用管理员身份打开任务管理器。

## 命令

```powershell
# 图形界面
JXUST-DrCom.exe

# 后台守护（计划任务实际执行的就是这条）
JXUST-DrCom.exe watch

# 装卸开机自启（各弹一次 UAC）
JXUST-DrCom.exe --install-task
JXUST-DrCom.exe --remove-task

# 从源码跑
python drcom.py status        # 看在线状态 / 客户端进程 / 权限
python drcom.py watch --once  # 只查一轮，掉线才处理
python drcom.py login         # 手动触发一次恢复
```

## 配置

关键项（完整见 [config.example.json](config.example.json)）：

| 项 | 默认 | 含义 |
| --- | --- | --- |
| `enabled` | `true` | 检测开关 |
| `portal_login` | `false` | 网页直接认证。默认关闭：不存密码，只走客户端守护 |
| `client_guard` | `true` | 允许重启客户端 |
| `client_exe` | `C:\Drcom\DrUpdateClient\DrMain.exe` | **入口必须是 DrMain**，单启 DrClient 是孤儿进程；路径不存在时自动探测 |
| `check_interval` | `20` | 轮询间隔（秒） |
| `fail_threshold` | `2` | 连续几次失败判掉线 |
| `client_restart_cooldown` | `150` | 重启冷却（秒），防止反复杀客户端 |
| `client_restart_max` | `3` | 每轮掉线最多重启几次 |
| `auth_wait_seconds` | `180` | 认证最长等待 |
| `dialog_title` / `dialog_button` / `dialog_choice` | 网络选择 / 确定 / 校园电信 | 弹窗识别与选择 |
| `tray_icon` / `tray_promote` | `true` / `true` | 托盘开关 / 是否强制显示在可见区 |

## 工作原理（本机实测）

| 事实 | 说明 |
| --- | --- |
| 网关 `172.22.0.1` 响应头 `Server: DrcomServer1.6` | 城市热点 Dr.COM |
| 未认证时 HTTP 被 `302` 到 `http://172.22.255.35` | 网页门户 `/drcom/login?DDDDD=&upass=&0MKKey=123456` |
| 认证成功后多出名为 `Dr.COM` 的 PPP 接口 | 客户端走私有协议 + 内核驱动，纯协议模拟风险高，所以选择「守护客户端」 |
| `DrMain.exe` / `DrClient.exe` 清单都是 `requireAdministrator` | 结束/启动客户端栈必须提权 |
| 客户端重启后必弹「网络选择」 | 不点「确定」认证一直卡着 |

**在线判定**：裸 socket 直连 3 个公网 IP 的 443 + HTTP `generate_204` 是否被劫持跳转，
双重判断，绕开本机代理（`127.0.0.1:7897` 之类）。

**恢复流程**：连续 2 次失败 → 先点掉残留弹窗 → 再试网页认证（若开启）→ 清残留进程 →
启动 `DrMain.exe` → 自动点「网络选择」→ 等认证（每 30 秒打进度）。

## 从源码构建 exe

```powershell
pip install pyinstaller
python gen_icon.py
python -m PyInstaller --noconfirm --onefile --noconsole --name JXUST-DrCom `
    --icon app.ico --hidden-import tray gui.py
```

产物在 `dist\JXUST-DrCom.exe`（约 12 MB，单文件，自带 Python 运行时）。
也可以直接跑 [`.github/workflows/build-exe.yml`](.github/workflows/build-exe.yml)：推 tag 或在
Actions 页面手动触发，自动出 exe。

## 实现细节（踩过的坑）

- **托盘图标**：ctypes + `Shell_NotifyIconW`，图标是运行时用 GDI 画的圆点（`CreateDIBSection` →
  `CreateIconIndirect`）。**所有 Win32 函数必须声明 `argtypes/restype`**，否则 64 位句柄被当
  `c_int` 传，大句柄直接 `OverflowError: int too long to convert`。
- **Win11 可见区**：新图标默认进「显示隐藏的图标」折叠区。改
  `HKCU\Control Panel\NotifyIconSettings\<hash>\IsPromoted = 1` 再 `NIM_DELETE` + `NIM_ADD`
  让系统重读。注意同一工具提示会有多条历史记录（不同 exe 各一条），**必须按 `ExecutablePath`
  精确匹配**，只按提示文字模糊匹配会提升错条目。
- **不闪黑窗**：`pythonw` / `--noconsole` 下每次调 `tasklist`、`taskkill`、`netsh` 都会新建控制台窗口。
  全部走 `CREATE_NO_WINDOW` + `STARTF_USESHOWWINDOW/SW_HIDE`。验证方式：守护进程的子进程里
  没有 `conhost.exe`。
- **界面 ↔ 守护通信**：不用窗口消息（守护是管理员身份，普通权限界面杀不掉它），改用两个小文件
  `.check_now` / `.stop_now`，守护每 0.5 秒看一次；状态用 `logs/status.json` 回传给界面。
- **计划任务重启**：`schtasks /End` 杀不掉 onefile 打包出的子进程；且 `/Run` 太快会被
  `MultipleInstancesPolicy=IgnoreNew` 吃掉。所以先发文件信号让守护自己优雅退出，再带重试地 `/Run`。

## 许可

[MIT](LICENSE)

仅供学习与自用。使用前请确认不违反学校的网络使用规定。