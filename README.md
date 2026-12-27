# WorkBuddy 自动签到（开机自启版）

开机登录 Windows 后自动运行一次，为 **WorkBuddy 桌面端当前登录的账号**领取每日签到积分。
桌面端每个版本（国内版 / 国际版 WorkBuddy AI）当前登录的账号各领一次，
拿到「签到完成」或「今日已领取」后，进程立即自行退出。

- 每个版本的客户端各领一次：国内版 `WorkBuddy` 与国际版 `WorkBuddy AI` 同时登录时两个账号都领，
  只登录一个版本时就只领那一个，换账号后无需任何配置
- 同一版本在本机留有多份登录文件（新旧客户端写在不同位置）时只认最近写入的那份；
  被服务端拒绝才改试同一版本的较早副本，不再拿旧副本去顶替当前登录
- 开机时签到常先于客户端续期令牌：被 401 拒绝的账号会等客户端续期（最多 5 分钟），续期后补试一次
- 开机启动项**自愈**：缺了就建、指向失效就重写，目录迁移后跑一次即完成迁移
- 只在开机时运行一次：没有定时器，没有轮询，无窗口，不常驻
- 只用 Python 标准库，不需要 `pip install` 任何第三方包
- 每次运行都写一行 JSON 日志，成功、失败、脚本崩溃都有记录
- 附带离线自检套件（85 个用例），改代码后可随时回归

---

## 目录

- [运行流程](#运行流程)
- [前置条件](#前置条件)
- [安装](#安装)
- [日常使用与日志](#日常使用与日志)
- [命令一览](#命令一览)
- [重试规则](#重试规则)
- [配置项](#配置项)
- [工作原理](#工作原理)
- [离线自检](#离线自检)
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
       └─ pythonw.exe boot_claim.py            （无窗口）
            ├─ 自愈开机启动项（缺了就建、指向别处就重写）
            ├─ 枚举桌面端登录凭据，按客户端版本分组（国内版 / 国际版）
            │   （开机时还没登录就先等一会儿，登录出现即接上，最多 5 分钟）
            ├─ 每个版本当前登录的账号各领一次
            │     ├─ 被服务端拒绝（401/403）→ 等客户端续期令牌后补试一次
            │     │     （同一版本还有较早的副本时，也会先改试那份）
            │     └─ 网络不通 → 限 3 轮重试，各账号互不影响
            ├─ 判定结果（每个账号单独判定）：
            │     CLAIMED   签到完成
            │     ALREADY   今日已领取
            │     DEFERRED  服务端处理中，本轮未确认
            │     FAILED    领取失败（附原因）
            ├─ 全部账号 CLAIMED / ALREADY → 退出码 0，进程结束
            └─ 任一账号未完成    → 退出码 1，原因写入 signin.log
```

| 特征 | 说明 |
|---|---|
| 领取对象 | 桌面端每个版本（国内版 / 国际版 WorkBuddy AI）当前登录的账号，各领一次 |
| 触发方式 | 仅开机登录时一次（启动文件夹） |
| 自动关闭 | 判定结束后进程自行退出，不留窗口、不留后台进程 |
| 幂等 | 重复运行只会得到「今日已领取」，不会多领 |
| 单实例 | 同一时间只允许一个领取进程，重复启动记 `SKIPPED` |
| 只读凭据 | 只读桌面端的登录文件，从不写入或改写它 |

## 前置条件

- 已安装并**登录过 WorkBuddy 桌面端**（国内版或国际版 WorkBuddy AI，或两者）。
  凭据由客户端登录后写到本机，脚本读取它来调用签到接口
- 本机有 **Python 3.8 或更高版本**（不需要 pip）
- 操作系统为 **Windows**（启动文件夹、`pythonw.exe`、安装脚本是 Windows 机制；
  `signin.py` 的调试命令在 macOS / Linux 上也能运行）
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

1. 定位 `pythonw.exe`——会自动跳过 Windows 商店的 0 字节占位别名；
   找不到时可手动填脚本顶部的 `$ManualPythonw`
2. 定位 `boot_claim.py`——找不到时可手动填 `$ManualBoot`
3. 在「启动」文件夹写入 `WorkBuddy 自动签到.lnk`，目标为 `pythonw.exe "…\boot_claim.py"`

安装脚本**不注册任何计划任务**，可重复运行，快捷方式会按最新路径覆盖。

**3. 验证**

```powershell
python boot_claim.py
```

看到 `"result": "DONE"` 即说明安装成功；登录了两个版本的客户端时，`accounts` 里会有
国内版与国际版两个账号的记录。

> **目录移动 / 改名**：快捷方式记录的是绝对路径。把项目目录拷到新位置后，在新目录手动
> 运行一次 `python boot_claim.py`，脚本会把启动项重写到当前位置（`autostart` 字段为
> `repaired`）；或者重新运行一次 `install-windows.ps1`。若旧目录被直接删除，开机时
> 快捷方式找不到目标，只能用上面两种方式之一修复。

> **两个 `.ps1` 必须保持 UTF-8 with BOM 编码**。Windows PowerShell 5.1 读无 BOM 的
> UTF-8 会把中文读乱甚至无法解析（报 `Unexpected token`）。用 VS Code 编辑后，请在
> 右下角把编码切回「UTF-8 with BOM」再保存。

## 日常使用与日志

**开机自动**：不需要任何操作。登录 Windows 后自动跑一次，网络正常时几秒内结束。

**换了账号**：不用改任何配置。下次开机（或手动运行一次）领的就是新登录的账号；
国内版与国际版各认各的当前登录账号。

**手动补领**：

```powershell
python boot_claim.py        # 结果同时打到控制台并写入 signin.log
```

**日志**：`signin.log`。两个脚本每次运行都会追加一行带时间戳前缀的 JSON，
无论成功、失败还是脚本自身崩溃：

- `boot_claim.py`：一行汇总（开机自启写的就是这一行，`step: boot-claim`）
- `signin.py` 的每条命令：各写一行，`command` 字段标明是哪条命令
- 脚本启动失败或运行中崩溃：写一行 `result: ERROR`，`report` 里是异常类型与原因
- 只有不带参数运行 `signin.py`（只打印帮助）不写日志

**先看 `result` 字段**，它说明这一次的结局：

| `result` | 含义 |
|---|---|
| `DONE` / `OK` | 全部账号完成或今日已领取（`OK` 是 `status` / `doctor` 的成功） |
| `PARTIAL` | 有账号未完成，看 `accounts` 里各账号的 `state` 与 `report` |
| `SKIPPED` | 已有一个实例在跑，本次跳过 |
| `NO_ACCOUNTS` | 磁盘上找不到任何桌面端登录凭据（`looked_in` 列出找过的路径） |
| `NETWORK` / `TIMEOUT` | 网络不可达 / 时间预算耗尽 |
| `SERVER_ERROR` | 服务端 HTTP 5xx |
| `AUTH_REJECTED` / `FORBIDDEN` | HTTP 401 / 403，`http` 字段是状态码 |
| `ERROR` | 脚本异常，或服务端明确拒绝（`report` 里是原因） |
| `REMOVED` | 调用了已停用的命令，未发任何请求 |

`boot_claim.py` 的一行长这样（登录了两个版本的客户端，今天都已经领过）：

```text
[2026-12-19 17:20:05] {"result": "DONE", "step": "boot-claim",
 "accounts": [
   {"edition": "cn", "uid": "13b99c06…", "auth_file": "workbuddy-desktop.info",
    "state": "ALREADY", "code": 0, "credits_gained": null, "report": "今日已领取"},
   {"edition": "ai", "uid": "58cee165…", "auth_file": "workbuddy-desktop-ai.info",
    "state": "ALREADY", "code": 0, "credits_gained": null, "report": "今日已领取"}],
 "state": "ALREADY", "code": 0, "credits_gained": null, "autostart": "ok",
 "report": "国内版 13b99c06…：今日已领取；国际版 58cee165…：今日已领取",
 "needs_attention": false}
```

真领到积分的那次，对应账号的 `state` 是 `CLAIMED`，`credits_gained` 是实发数，
顶层 `credits_gained` 是各账号之和：

```text
[2026-12-20 09:31:04] {"result": "DONE", "step": "boot-claim",
 "accounts": [
   {"edition": "cn", "uid": "13b99c06…", "auth_file": "workbuddy-desktop.info",
    "state": "CLAIMED", "code": 0, "credits_gained": 100, "report": "签到完成（+100）"},
   {"edition": "ai", "uid": "58cee165…", "auth_file": "workbuddy-desktop-ai.info",
    "state": "CLAIMED", "code": 0, "credits_gained": 25, "report": "签到完成（+25）"}],
 "state": "CLAIMED", "code": 0, "credits_gained": 125, "autostart": "ok",
 "report": "国内版 13b99c06…：签到完成（+100）；国际版 58cee165…：签到完成（+25）",
 "needs_attention": false}
```

主要字段：

| 字段 | 含义 |
|---|---|
| `result` | 见上表 |
| `accounts` | 每个账号一条，顺序固定国内版在前、国际版在后；每个账号的字段见下表 |
| `state` | 整次运行的汇总：全部账号完成时为 `CLAIMED`（本次有实领）或 `ALREADY`；否则优先 `DEFERRED`，再否则 `FAILED` |
| `code` | 脚本内部返回码：`0` 成功、`1` 未完成、`2` 异常 |
| `credits_gained` | 各账号实发积分之和；没有任何账号实领时为 `null` |
| `report` | 一句人话结论或失败原因（含 HTTP 状态码）。多账号时为「国内版 uid：…；国际版 uid：…」 |
| `needs_attention` | 等价于 `result != DONE` |
| `autostart` | 本次对开机启动项的处理：`ok` 已正确指向本目录、`created` 新建、`repaired` 修复了指向失效的启动项、`failed` 写入失败、`disabled` 已用 `WORKBUDDY_NO_AUTOSTART=1` 关闭、`unavailable` 找不到「启动」文件夹、`skipped` 已有实例在跑 |
| `update_hint` | 失败时附带的处理提示（凭据类去桌面端重新登录，网络类稍后重跑） |
| `refresh_error` | 仅在等待客户端续期令牌期间出错时出现：轮询凭据文件时遇到的异常 |
| `looked_in` | 仅 `NO_ACCOUNTS` 时出现：找过的全部路径 |

`accounts` 里每个账号的字段：

| 字段 | 含义 |
|---|---|
| `edition` | `cn` 国内版 / `ai` 国际版（WorkBuddy AI） |
| `uid` | 该账号 uid 的前 8 位，用于区分不同账号 |
| `auth_file` | 本次使用的登录文件名（例如 `workbuddy-desktop.info`、`workbuddy-desktop-ai.info`） |
| `state` | `CLAIMED`、`ALREADY`、`DEFERRED`、`FAILED` |
| `code` | 该账号的返回码：`0` 成功、`1` 未完成、`2` 异常 |
| `credits_gained` | 该账号本次实发积分；`ALREADY` 时为 `null` |
| `report` | 该账号的结论或失败原因（含 HTTP 状态码） |
| `fallbacks` | 仅在改试过同一版本的较早副本时出现：被放弃的副本列表，每项含 `uid`、`auth_file`、`state`、`report` |

**退出码**：`0` 全部账号完成或今日已领取；`1` 任一账号未完成；`2` 脚本异常
（已停用的命令、参数错误、运行中崩溃）。

## 命令一览

```powershell
python boot_claim.py                         # 开机自启的入口：国内版 / 国际版当前登录的账号各领一次后退出
python signin.py status                      # 只查签到状态
python signin.py claim                       # 只领取签到（幂等）
python signin.py all                         # 查状态 + 领取
python signin.py doctor                      # 离线检查凭据格式与解密能力，不联网
python selftest.py                           # 离线自检：85 个用例跑全部代码路径
```

说明：

- `boot_claim.py` 认桌面端**每个版本当前登录**的账号：国内版 `workbuddy-desktop.info` 与
  国际版 `workbuddy-desktop-ai.info` 各取最近写入的那份，各领一次
- `signin.py` 的各条命令只处理**单份凭据**：默认取磁盘上最近写入的那份桌面端凭据，
  设置了 `WORKBUDDY_AUTH_FILE` 时用指定的那一份
- 不带参数运行 `signin.py` 只打印帮助，不会执行领取
- `auto`、`silent`、`growth`、`silent-poll`、`silent-growth`、`auto-all`、`silent-all`
  已停用：执行只返回 `REMOVED`，不会发出任何请求
- `bind` / `accounts` / `use` / `unbind` 已移除：执行只返回 `REMOVED` 并说明原因
  （脚本只认当前登录的账号）
- `--account`、`--from`、`--force` 参数已移除，传入会直接报错退出

## 重试规则

`signin.py` 内部（每次请求）：

| 失败类型 | 行为 |
|---|---|
| 网络不可达 | 按 5 / 15 / 30 / 60 / 90 秒退避重试 |
| 服务端 HTTP ≥ 500 | 3 秒、10 秒后各补试一次 |
| 时间预算耗尽 | 记 `TIMEOUT`，本次运行不再发请求 |

`boot_claim.py` 外层（整次运行，各账号独立计算）：

| 失败类型 | 行为 |
|---|---|
| 网络类失败 | 每个账号最多跑 3 轮，轮间隔 15 秒、45 秒；整个脚本最长占用 480 秒 |
| 服务端拒绝认证（HTTP 401） | 开机时签到常先于客户端启动，磁盘上还是上一轮的旧令牌：最多等 5 分钟让客户端续期（每 5 秒轮询凭据文件的修改时间），续期后该账号补试一次（不占重试轮次）；`WORKBUDDY_LIVE_WAIT_SECONDS=0` 表示不等 |
| 401/403 且同一版本还有较早的登录副本 | 改试那份副本；被放弃的那份记在该账号的 `fallbacks` 里；全部被拒才记 `FAILED` |
| 权限拒绝（HTTP 403）、凭据过期、凭据缺失 | 不重试，直接记 `FAILED`（有较早副本时先改试那份） |
| 服务端返回「请求处理中」 | 回查一次签到状态：已签记 `ALREADY`，仍未签记 `DEFERRED` |
| `DEFERRED` | 不重复提交：服务端正在处理同一笔领取，本轮不再重试，下次开机再查 |

## 配置项

以下环境变量均为可选：

| 变量 | 作用 | 默认值 |
|---|---|---|
| `WORKBUDDY_AUTH_FILE` | 手动指定桌面端凭据文件路径（设置后 `boot_claim.py` 也只领这一个账号） | 自动探测 |
| `WORKBUDDY_EXE` | 指定用于解密凭据的客户端可执行文件 | 自动探测 |
| `WORKBUDDY_SIGNIN_LOG` | 日志文件路径 | 脚本同目录 `signin.log` |
| `WORKBUDDY_BUDGET_SECONDS` | 单次运行的网络请求时间预算（秒），上限 540 | `420` |
| `WORKBUDDY_LIVE_WAIT_SECONDS` | 401 时最多等客户端续期多少秒 | `300`，`0` 表示不等 |
| `WORKBUDDY_NO_AUTOSTART` | 设为 `1` 后不再检查/修复开机启动项 | 未设置（会自愈） |

## 工作原理

1. **定位凭据**
   读取桌面端写入的登录文件，按客户端版本分组，每组取最近写入的一份：

   ```text
   %LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\workbuddy-desktop.info       国内版
   %LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\workbuddy-desktop-ai.info    国际版（WorkBuddy AI）
   ~/.workbuddy/auth/workbuddy-desktop.info                                        兼容路径（国内版旧位置）
   ```

   换账号后对应文件会被客户端改写，所以脚本永远领当前登录的那个账号。
   国内版与国际版各领各的；同一版本有多份文件时只认最近写入的那份，它被服务端拒绝
   （401/403）时才改试同一版本的较早副本，都不行才放弃。

2. **解密**
   凭据是 `sym-v1` 加密信封，密钥只存在于客户端运行时内。脚本以 `ELECTRON_RUN_AS_NODE=1`
   启动客户端程序做一次受限解密调用，明文令牌只留在内存里，不落盘、不打印。

3. **领取**
   按凭据里的 `domain` 自动选择接口（国内版 `https://copilot.tencent.com`，
   国际版 `https://www.workbuddy.ai`），与桌面端相同的两个接口：

   ```text
   POST /v2/billing/meter/checkin-activity-status   查询签到状态
   POST /v2/billing/meter/daily-checkin             领取今日积分
   ```

   接口是幂等的：今天已领过会返回「今天已签到，请明天再来」，脚本按 `ALREADY` 处理，不计失败。

4. **判定与退出**
   令牌续期由客户端自己完成，脚本只读不写。每个账号判定为 `CLAIMED` / `ALREADY` 即完成；
   全部账号完成后退出；否则按「重试规则」处理后再退出，结果写入日志。

5. **开机自启自愈**
   每次运行先检查「启动」文件夹里的快捷方式是否指向本目录：缺了就按当前位置重建，
   指向别处就重写，已正确则不动。这项不依赖 install-windows.ps1——把整个目录拷到
   新位置后手动跑一次 `python boot_claim.py` 就完成迁移。

签到接口由桌面端行为分析得来，服务端改版后可能失效。

## 离线自检

`selftest.py` 用假服务端替换网络层，把全部代码路径（含失败与重试）离线跑一遍：

```powershell
python selftest.py
```

- 85 个用例，覆盖命令行参数、status / claim / all / doctor、重试与预算、
  国内版与国际版各领一次、同一版本的副本回退、401 等待续期、开机自启自愈、单实例锁、脱敏等
- 不需要网络、不需要登录凭据、不需要安装 WorkBuddy，任何机器都能跑
- 改过 `signin.py` / `boot_claim.py` 之后请先跑一遍再部署

## 排错

| 现象 | 原因与处理 |
|---|---|
| `NO_ACCOUNTS` | 找不到桌面端登录凭据，且等待期满仍没登录（`report` 里写着等了多久）。先在桌面端登录，再手动运行一次；或用 `WORKBUDDY_AUTH_FILE` 指定文件 |
| 某个账号 `FAILED / AUTH_REJECTED（HTTP 401）` | 该账号磁盘上的令牌已被服务端拒绝，且等待期内客户端没有续期、也没有同一版本的较早副本可用。打开对应版本的桌面端确认仍是登录状态，再手动运行一次 `python boot_claim.py` |
| 国内版成功、国际版失败（或相反） | 两个账号互不影响，`accounts` 里各自记录。失败的照上一行处理，成功的那个不受影响 |
| 账号带 `fallbacks` | 正常现象：最近写入的那份登录文件被服务端拒绝，已改试同一版本的较早副本；`uid` 与 `auth_file` 是最终使用的那个 |
| `EXPIRED` | 凭据过期。在桌面端重新登录后再运行 |
| `RUNTIME_NOT_FOUND` | 找不到用于解密的客户端程序。确认 WorkBuddy 桌面端已安装，或用 `WORKBUDDY_EXE` 指定 |
| `NETWORK` / `TIMEOUT` | 开机时网络未就绪或请求预算耗尽。脚本会自动重试 3 轮；仍失败则记 `PARTIAL`，下次开机再领 |
| `SERVER_ERROR` | 服务端 5xx。脚本会在 3 秒、10 秒后各补试一次；仍失败则记 `PARTIAL`，稍后手动运行一次 |
| `DEFERRED` | 服务端正在处理同一笔领取，本轮未确认。不会重复提交 |
| `SKIPPED` | 已有一个领取进程在运行，本次启动跳过 |
| 开机后没有新的日志行 | 手动运行一次 `python boot_claim.py` 看输出的 `autostart` 字段：`created` / `repaired` 即启动项已修复；`disabled` 说明设置了 `WORKBUDDY_NO_AUTOSTART`。再在「任务管理器 → 启动应用」里确认 `WorkBuddy 自动签到` 没有被禁用 |
| 日志里出现 `result: ERROR` / `脚本运行异常（…）` | 脚本自身崩溃，括号里是异常类型与原因。`启动失败：无法加载 signin.py` 表示 `signin.py` 丢失或损坏 |
| 安装时找不到 `pythonw.exe` | 安装 Python 3（勾选 Add to PATH），或填写 `install-windows.ps1` 顶部的 `$ManualPythonw`。脚本会跳过 Windows 商店的 0 字节占位别名 |
| 安装脚本报 `Unexpected token` 之类语法错误 | `.ps1` 必须保持 **UTF-8 with BOM** 编码（见「安装」一节的说明） |

排查最快的两条：

```powershell
python signin.py doctor                       # 离线自检：凭据格式与解密能力
python signin.py status                       # 看最近写入那份凭据对应账号的原始返回
```

## 已知限制

- **每个版本只领当前登录的一个账号**。国内版与国际版各领各的；同一版本登录过两个不同账号时，
  默认领最近登录的那个，另一个需要 `WORKBUDDY_AUTH_FILE=<路径> python boot_claim.py` 单独跑一次
- **只在开机登录时触发一次**。电脑当天没有重启就不会自动签到，需要时手动运行 `python boot_claim.py`
- 开机时若客户端还没启动或还没登录，脚本最多等 5 分钟（登录一出现就接着领）；超时则本次跳过，登录后手动运行一次即可
- 上述等待只覆盖开机后几分钟内的登录。若你开机后很久才登录，当天那一次仍需手动补领
- 仅支持 Windows 的开机自启（`signin.py` 的调试命令在 macOS / Linux 上也能运行）
- 签到接口不是公开文档，WorkBuddy 客户端或服务端更新后可能需要调整

## 目录结构

仓库中的文件：

```text
workbuddy-auto-signin/
├─ boot_claim.py              开机自启的入口：自愈启动项、按版本读凭据、各账号领取、判定、退出
├─ signin.py                  凭据解密、签到接口与调试命令
├─ selftest.py                离线自检套件（85 个用例，假服务端，不联网）
├─ install-windows.ps1        安装：写一个开机启动项（UTF-8 with BOM）
├─ uninstall-windows.ps1      卸载：删掉那个启动项（UTF-8 with BOM）
├─ README.md                  本文
├─ LICENSE                    MIT
└─ .gitignore
```

运行后在本目录生成、**不属于仓库**的内容（已被 `.gitignore` 忽略）：

```text
├─ signin.log                 运行日志（每次运行追加一行）
├─ .boot-claim.lock           单实例锁
└─ __pycache__/               Python 字节码缓存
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
- 脚本不打印令牌，日志只含账号 uid 前 8 位、签到状态与积分；输出经脱敏处理，
  已知形态的令牌即使出现在响应里也会被替换
- 解密依赖本机已安装的客户端运行时，脚本内不含任何密钥
- 脚本不保存任何凭据副本：只读客户端自己的登录文件。`.gitignore` 已忽略 `signin.log`、
  `*.lock` 和 `__pycache__/`；执行 `git add` 之前仍建议用 `git status` 确认一遍
- 仅用于本人账号的每日签到，请自行确认符合 WorkBuddy 的活动规则

## 许可

MIT，见 [LICENSE](LICENSE)。
