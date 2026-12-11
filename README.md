# WorkBuddy 自动签到（开机自启版）

开机登录 Windows 后自动运行一次，为 **WorkBuddy 桌面端当前登录的账号**领取每日签到积分。
拿到「签到完成」或「今日已领取」后，脚本立即自行关闭。

- 只领**当前登录**的那一个账号（客户端同一时刻只保存一份登录态）
- 只在开机时运行一次，没有定时器，没有轮询
- 无窗口、不常驻，跑完即退出
- 只用 Python 标准库，不需要安装任何第三方包
- 每次运行都写日志，成功、失败、脚本崩溃都有记录

---

## 目录

- [运行流程](#运行流程)
- [前置条件](#前置条件)
- [安装](#安装)
- [日常使用与日志](#日常使用与日志)
- [命令一览](#命令一览)
- [配置项](#配置项)
- [工作原理](#工作原理)
- [排错](#排错)
- [已知限制](#已知限制)
- [目录结构](#目录结构)
- [卸载](#卸载)
- [安全说明](#安全说明)
- [许可](#许可)

---

## 运行流程

```text
开机登录 Windows
  └─ 「启动」文件夹里的 WorkBuddy 自动签到.lnk
       └─ pythonw.exe boot_claim.py          （无窗口）
            ├─ 读取桌面端当前的登录凭据
            │   （开机时还没登录就先等一会儿，登录出现即接上，最多 5 分钟）
            ├─ 领取该账号的签到，判定结果：
            │     CLAIMED   签到完成
            │     ALREADY   今日已领取
            │     DEFERRED  服务端处理中，本轮未确认
            │     FAILED    领取失败（附原因）
            ├─ CLAIMED / ALREADY → 退出码 0，进程结束
            └─ 未完成             → 退出码 1，原因写入 signin.log
```

| 特征 | 说明 |
|---|---|
| 领取对象 | 桌面端当前登录的账号，换账号后无需任何配置 |
| 触发方式 | 仅开机登录时一次（启动文件夹） |
| 自动关闭 | 判定结束后进程自行退出，不留窗口、不留后台进程 |
| 幂等 | 重复运行只会得到「今日已领取」，不会多领 |
| 单实例 | 同一时间只允许一个领取进程，重复启动会被跳过 |
| 只读凭据 | 只读桌面端的登录文件，从不写入或改写它 |

## 前置条件

- 已安装并**登录过 WorkBuddy 桌面端**。凭据由客户端登录后写到本机，脚本读取它来调用签到接口
- 本机有 **Python 3.8 或更高版本**（不需要 `pip install`）
- 操作系统为 **Windows**（启动文件夹、`pythonw.exe`、PowerShell 安装脚本都是 Windows 机制）
- 当前用户的「启动」文件夹可写：
  `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`

## 安装

**1. 获取代码**

```powershell
git clone <本仓库地址>
cd workbuddy-auto-signin
```

不用 git 也可以：在仓库页面选择 **Code → Download ZIP**，解压后进入目录。

**2. 安装开机自启**

在项目目录下运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
```

脚本做三件事：

1. 定位 `pythonw.exe`（找不到时可手动填脚本顶部的 `$ManualPythonw`）
2. 定位 `boot_claim.py`（找不到时可手动填 `$ManualBoot`）
3. 在「启动」文件夹写入 `WorkBuddy 自动签到.lnk`，目标为 `pythonw.exe "…\boot_claim.py"`

安装脚本**不注册任何计划任务**，可重复运行，快捷方式会按最新路径覆盖。

> 快捷方式里记录的是 `boot_claim.py` 的绝对路径。**目录改名或移动后必须重新运行一次本脚本**，
> 否则开机时找不到脚本，也不会留下任何日志。

**3. 验证**

```powershell
python boot_claim.py
```

看到 `"result": "DONE"` 即说明安装成功。

## 日常使用与日志

**开机自动**：不需要任何操作。登录 Windows 后自动跑一次，网络正常时几秒内结束。

**换了账号**：不用改任何配置。下次开机（或手动运行一次）领的就是新登录的账号。

**手动补领**：

```powershell
python boot_claim.py        # 结果同时打到控制台并写入 signin.log
```

**日志**：`signin.log`。**两个脚本每次运行都会追加一行 JSON**，无论成功、失败还是脚本自身崩溃：

- `boot_claim.py`：一行汇总（开机自启写的就是这一行）
- `signin.py` 的每条命令：各写一行，带 `command` 字段标明是哪条命令（如 `status`、`claim`、`doctor`）
- 脚本启动失败或运行中崩溃：写一行 `result: ERROR`，`report` 里是异常类型与原因
- 只有不带参数运行 `signin.py`（只打印帮助）不写日志

`boot_claim.py` 的一行长这样：

```text
[2026-01-15 09:30:12] {"result": "DONE", "step": "boot-claim", "account": "current", "uid": "a1b2c3d4…",
 "state": "ALREADY", "code": 0, "credits_gained": null, "report": "今日已领取", "needs_attention": false}
```

真领到积分的那次，`state` 是 `CLAIMED`，`credits_gained` 是实发数：

```text
[2026-01-16 09:31:04] {"result": "DONE", "step": "boot-claim", "account": "current", "uid": "a1b2c3d4…",
 "state": "CLAIMED", "code": 0, "credits_gained": 100, "report": "签到完成（+100）", "needs_attention": false}
```

| 字段 | 含义 |
|---|---|
| `result` | `DONE` 完成或今日已领取；`PARTIAL` 未完成；`SKIPPED` 已有实例在跑；`NO_ACCOUNTS` 找不到登录凭据；`ERROR` 脚本异常 |
| `state` | `CLAIMED`、`ALREADY`、`DEFERRED`、`FAILED` |
| `code` | 脚本内部返回码：`0` 成功、`1` 未完成、`2` 异常 |
| `account` | 固定为 `current`，表示桌面端当前登录的账号 |
| `uid` | 该账号 uid 的前 8 位，用于区分不同账号 |
| `credits_gained` | 本次实发积分；`ALREADY` 时为 `null` |
| `report` | 一句人话结论或失败原因（含 HTTP 状态码） |
| `needs_attention` | 等价于 `result != DONE` |

**退出码**：`0` 完成或今日已领取；`1` 未完成；`2` 脚本异常（已停用的命令、参数错误、运行中崩溃）。

**重试规则**：

| 失败类型 | 行为 |
|---|---|
| 网络抖动、超时 | 最多跑 3 轮，轮间隔 15 秒、45 秒；整个脚本最长占用 480 秒 |
| 服务端拒绝认证（HTTP 401） | 开机时签到常先于客户端启动，磁盘上还是上一轮的旧令牌：最多等 5 分钟让客户端续期，续期后补试一次（`WORKBUDDY_LIVE_WAIT_SECONDS` 可调，`0` 为不等） |
| 权限拒绝（HTTP 403）、凭据过期、凭据缺失 | 不重试，直接记 `FAILED` |
| 服务端返回「请求处理中」 | 回查一次状态，已签记 `ALREADY`，仍未签记 `DEFERRED` |

## 命令一览

```powershell
python boot_claim.py                         # 开机自启的入口：领取当前登录账号后退出
python signin.py claim [--account <名字|current>]   # 只领取签到（幂等）
python signin.py status [--account <名字|current>]  # 只查签到状态
python signin.py all [--account <名字|current>]     # 查状态 + 领取
python signin.py doctor                      # 离线检查凭据格式与运行时能力，不解密、不联网
```

说明：

- 不写 `--account` 时一律用**桌面端当前登录**的账号（等价于 `--account current`）
- 不带参数运行 `signin.py` 只打印帮助，不会执行领取
- `signin.py` 中 `auto`、`silent`、`growth`、`silent-poll`、`silent-growth` 这几个命令已停用，
  执行只返回 `REMOVED`，不会发出任何请求
- `bind` / `accounts` / `use` / `unbind` 已移除：执行只返回 `REMOVED` 并说明原因（脚本只认当前登录的账号）

## 配置项

以下环境变量均为可选：

| 变量 | 作用 | 默认值 |
|---|---|---|
| `WORKBUDDY_AUTH_FILE` | 手动指定桌面端凭据文件路径 | 自动探测 |
| `WORKBUDDY_EXE` | 指定用于解密凭据的客户端可执行文件 | 自动探测 |
| `WORKBUDDY_SIGNIN_LOG` | 日志文件路径 | 脚本同目录 `signin.log` |
| `WORKBUDDY_BUDGET_SECONDS` | 单次运行的网络请求时间预算（秒） | `420`，上限 `540` |
| `WORKBUDDY_LIVE_WAIT_SECONDS` | 401 时最多等客户端续期多少秒 | `300`，`0` 表示不等 |

## 工作原理

1. **定位凭据**
   读取桌面端写入的登录文件：
   `%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\workbuddy-desktop.info`
   （AI 版为 `workbuddy-desktop-ai.info`；也可用 `WORKBUDDY_AUTH_FILE` 指定）。
   换账号后这份文件会被客户端改写，所以脚本永远领当前登录的那个账号，不需要额外配置。

2. **解密**
   凭据是 `sym-v1` 加密信封，密钥只存在于客户端运行时内。脚本以 `ELECTRON_RUN_AS_NODE=1`
   启动客户端程序做一次受限解密调用，明文令牌只留在内存里，不落盘、不打印。

3. **领取**
   调用官方接口（与桌面端相同，国内版 `https://copilot.tencent.com`）：

   ```text
   POST /v2/billing/meter/checkin-activity-status   查询签到状态
   POST /v2/billing/meter/daily-checkin             领取今日积分
   ```

   接口是幂等的：今天已领过会返回「今天已签到，请明天再来」，脚本按 `ALREADY` 处理，不计失败。

4. **判定与退出**
   令牌续期由客户端自己完成，脚本只读不写。判定为 `CLAIMED` / `ALREADY` 即退出；
   否则按「重试规则」处理后再退出，结果写入日志。

签到接口由桌面端行为分析得来，服务端改版后可能失效。

## 排错

| 现象 | 原因与处理 |
|---|---|
| `NO_ACCOUNTS` | 找不到桌面端登录凭据，且等待期满仍没登录（`report` 里写着等了多久）。先在桌面端登录，再手动运行一次；或用 `WORKBUDDY_AUTH_FILE` 指定文件 |
| `FAILED / AUTH_REJECTED（HTTP 401）` | 磁盘上的令牌已被服务端拒绝，且等待期内客户端没有启动续期。打开桌面端确认仍是登录状态，再手动运行一次 `python boot_claim.py` |
| `EXPIRED` | 凭据过期。在桌面端重新登录后再运行 |
| `RUNTIME_NOT_FOUND` | 找不到用于解密的客户端程序。确认 WorkBuddy 桌面端已安装，或用 `WORKBUDDY_EXE` 指定 |
| `NETWORK` / `TIMEOUT` | 开机时网络未就绪。脚本会自动重试 3 轮；仍失败则记 `PARTIAL`，下次开机再领 |
| `DEFERRED` | 服务端正在处理同一笔领取，本轮未确认。不会重复提交 |
| `SKIPPED` | 已有一个领取进程在运行，本次启动跳过 |
| 开机后没有新的日志行 | 检查启动文件夹里的快捷方式是否指向本目录的 `boot_claim.py`（项目目录改名或移动后，需重新运行一次 `install-windows.ps1`）；在「任务管理器 → 启动应用」里确认 `WorkBuddy 自动签到` 没有被禁用 |
| 日志里出现 `result: ERROR` / `脚本运行异常（…）` | 脚本自身崩溃，括号里是异常类型与原因。`启动失败：无法加载 signin.py` 表示 `signin.py` 丢失或损坏 |
| 安装时找不到 `pythonw.exe` | 安装 Python 3，或填写 `install-windows.ps1` 顶部的 `$ManualPythonw` |

排查最快的两条：

```powershell
python signin.py doctor                       # 离线自检：凭据格式与解密能力
python signin.py status                       # 看当前登录账号的原始返回
```

## 已知限制

- **只领当前登录的那一个账号**。WorkBuddy 桌面端同一时刻只保存一份有效登录态，
  退出即结束该账号的会话，因此两个账号无法同时自动签到；换到另一个账号后，
  下次运行领的就是新的那个账号
- **只在开机登录时触发一次**。电脑当天没有重启就不会自动签到，需要时手动运行 `python boot_claim.py`
- 开机时若客户端还没启动或还没登录，脚本最多等 5 分钟（登录一出现就接着领）；超时则本次跳过，登录后手动运行一次即可
- 上述等待只覆盖开机后几分钟内的登录。若你开机后很久才登录，当天那一次仍需手动补领
- 仅支持 Windows 的开机自启（`signin.py` 的调试命令在 macOS / Linux 上也能运行）
- 签到接口不是公开文档，WorkBuddy 客户端或服务端更新后可能需要调整

## 目录结构

仓库中的文件：

```text
workbuddy-auto-signin/
├─ boot_claim.py              开机自启的入口：读取当前登录凭据、领取、判定、退出
├─ signin.py                  凭据解密、签到接口与调试命令
├─ install-windows.ps1        安装：写一个开机启动项
├─ uninstall-windows.ps1      卸载：删掉那个启动项
├─ README.md                  本文
├─ LICENSE                    MIT
└─ .gitignore
```

运行后在本目录生成、**不属于仓库**的内容（已被 `.gitignore` 忽略）：

```text
├─ signin.log                 运行日志（每次运行追加一行）
└─ .boot-claim.lock           单实例锁
```

## 卸载

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall-windows.ps1
```

脚本只删除「启动」文件夹里的 `WorkBuddy 自动签到.lnk`。
它不动脚本文件、登录态和 `signin.log`；想彻底清除，卸载后手动删除整个目录即可。

以后想恢复，重新运行 `install-windows.ps1`。

## 安全说明

- 脚本只读桌面端的登录文件，从不写入、不备份、不改写；令牌续期由客户端自己完成
- 脚本不打印令牌，日志只含账号 uid 前 8 位、签到状态与积分
- 解密依赖本机已安装的客户端运行时，脚本内不含任何密钥
- 脚本不保存任何凭据副本：只读客户端自己的登录文件。`.gitignore` 已忽略 `signin.log`、
  `*.lock` 和 `__pycache__/`；执行 `git add` 之前仍建议用 `git status` 确认一遍
- 仅用于本人账号的每日签到，请自行确认符合 WorkBuddy 的活动规则

## 许可

MIT，见 [LICENSE](LICENSE)。
