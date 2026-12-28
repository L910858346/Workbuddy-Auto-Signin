# WorkBuddy 自动签到（开机自启版）

开机登录 Windows 后自动运行一次，为 **WorkBuddy 桌面端当前登录的账号**领取每日签到积分：

- **国内版**（`WorkBuddy.exe`）与**国际版 WorkBuddy AI**（`WorkBuddyAI.exe`）各认各的当前登录，
  同时登录两个版本时两个账号各领一次；只登录一个版本就只领那一个
- 每个账号拿到「签到完成」或「今日已领取」后，进程立即自行退出，不留窗口、不常驻
- 没有定时器、没有轮询、不调用成长中心（礼物、任务、盲盒、兑换、抽奖、补登一个请求都不发）
- 只读桌面端自己写出的登录凭据，从不改写、不备份、不打印令牌
- 只用 Python 标准库，无需 `pip install`
- 附带离线自检套件（85 个用例，假网络 + 假解密助手，不联网、不读真实凭据）

---

## 目录

- [它做什么 / 不做什么](#它做什么--不做什么)
- [环境要求](#环境要求)
- [安装](#安装)
- [验证安装](#验证安装)
- [日常使用](#日常使用)
- [命令参考](#命令参考)
- [运行流程](#运行流程)
- [日志与退出码](#日志与退出码)
- [重试与等待规则](#重试与等待规则)
- [环境变量](#环境变量)
- [凭据位置与解密](#凭据位置与解密)
- [离线自检](#离线自检)
- [排错](#排错)
- [已知限制](#已知限制)
- [目录结构](#目录结构)
- [迁移、改名与卸载](#迁移改名与卸载)
- [安全说明](#安全说明)
- [许可](#许可)

---

## 它做什么 / 不做什么

`boot_claim.py` 是唯一入口，开机时由「启动」文件夹里的快捷方式拉起：

```text
开机登录 Windows
  └─ 启动文件夹：WorkBuddy 自动签到.lnk
       └─ pythonw.exe boot_claim.py                （无窗口）
            ├─ 自愈开机启动项（缺了建、指向别处重写、正确则不动）
            ├─ 枚举桌面端凭据，按客户端版本分组：国内版组、国际版组
            │    · 同一版本有多份文件时只认最近写入的那份
            │    · 开机时一份凭据都没有 → 先等一会儿（默认最多 300 秒，登录出现即接上）
            ├─ 每个版本当前登录的账号各领一次（互不影响）
            │    · 被服务端拒绝 → 先试同一版本的较早副本，再等客户端续期后补试一次
            │    · 网络 / 5xx 失败 → 最多重跑 3 轮（间隔 15、45 秒）
            ├─ 逐账号判定：CLAIMED / ALREADY / DEFERRED / FAILED
            ├─ 全部完成 → 退出码 0
            └─ 有账号未完成 → 退出码 1，原因写入 signin.log
```

| 项目 | 说明 |
|---|---|
| 领取对象 | 每个版本桌面端**当前登录**的账号（国内版、国际版各一个） |
| 触发方式 | 仅 Windows 登录时一次（启动文件夹快捷方式） |
| 领取接口 | 与桌面端相同的 `checkin-activity-status`（查状态）与 `daily-checkin`（领取） |
| 幂等 | 今天已领过会得到「今日已领取」，不会多领 |
| 单实例 | 同一时间只允许一个 `boot_claim.py` 进程（`.boot-claim.lock`），重复启动记 `SKIPPED` |
| 常驻 / 定时 | 无。跑完即退出，不注册计划任务 |

**明确不做的事**：

- 不保存账号清单、不做账号绑定、不存凭据快照——换账号后在客户端重新登录即可，下次运行自动跟随
- 不定时运行：电脑当天没重启就不会自动签到，需要时手动运行一次 `python boot_claim.py`
- 不调用成长中心，也不做任何轮询或常驻保活

以下命令名已被识别为**停用**，执行只返回 `REMOVED`（退出码 2），不发任何请求：

```text
auto  silent  growth  silent-poll  silent-growth  auto-all  silent-all
accounts  bind  use  unbind
```

以下参数已移除，传入直接报 `ERROR`（退出码 2）：

```text
--account / -a    --from / -f    --force
```

---

## 环境要求

- **Windows 10 / 11**（安装脚本、`pythonw.exe`、启动文件夹均为 Windows 机制）
- **Python 3.8 或更高版本**，无需第三方库；安装时建议勾选 *Add python.exe to PATH*
  以便安装脚本自动找到 `pythonw.exe`
- 已安装并**登录过** WorkBuddy 桌面端（国内版、国际版 WorkBuddy AI，或两者）
- 当前用户的「启动」文件夹可写：
  `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`

> `signin.py` 的调试命令在 macOS / Linux 上也能运行（凭据路径与运行时查找按平台探测）；
> 开机自启与 `install-windows.ps1` / `uninstall-windows.ps1` 仅面向 Windows。

---

## 安装

把压缩包解压到任意目录（目录里应有 `boot_claim.py`、`signin.py` 等文件），然后在该目录打开 PowerShell：

```powershell
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
```

也可以直接在 PowerShell 窗口里执行 `.\install-windows.ps1`（执行策略允许时可直接运行；
若提示「在此系统上禁止运行脚本」，再用上面带 `-ExecutionPolicy Bypass` 的写法）。
注意：在资源管理器里双击 `.ps1` 默认是用记事本打开、不会执行——请在 PowerShell 窗口里运行
（Windows 11 默认没有右键「使用 PowerShell 运行」菜单，本机亦如此）。

安装脚本按顺序做三件事，每一步都会打印结果：

1. **定位 `pythonw.exe`**：依次尝试 `PATH` 里的 `pythonw`、`python` 同目录、`C:\Python3*`、
   `%LOCALAPPDATA%\Programs\Python\Python3*`、`C:\Program Files\Python3*`、`py -3`。
   自动跳过 Windows 应用商店的 0 字节占位别名（双击只会弹商店页）
2. **定位 `boot_claim.py`**：优先取脚本所在目录，其次当前目录
3. **写入启动快捷方式** `WorkBuddy 自动签到.lnk`：指向 `pythonw.exe "…\boot_claim.py"`，
   工作目录为项目目录，窗口样式最小化

自动探测失败时，编辑 `install-windows.ps1` 顶部的两个变量后重跑：

```powershell
$ManualPythonw = "C:\Python313\pythonw.exe"
$ManualBoot    = "C:\Users\You\Desktop\workbuddy-auto-signin\boot_claim.py"
```

说明：

- 安装脚本**不需要管理员权限**，也不注册计划任务、不改注册表、不改环境变量
- 可重复运行：快捷方式会被最新路径覆盖
- **两个 `.ps1` 必须保存为 UTF-8 with BOM**。Windows PowerShell 5.1 读无 BOM 的 UTF-8
  会把中文读乱甚至报 `Unexpected token`；用 VS Code 编辑后请在右下角把编码切回「UTF-8 with BOM」

> **备选：不运行安装脚本时的自愈**：`boot_claim.py` 每次运行都会检查「启动」文件夹里的快捷方式
> 是否指向当前目录的 `boot_claim.py` 且使用 `pythonw.exe`；缺了就建，指向别处就重写。
> 也就是说，忘了运行 `install-windows.ps1` 时，在目标目录手动运行一次 `python boot_claim.py`
> 也会把启动项补建出来（输出 `autostart: created`）。正式安装仍建议直接运行 `install-windows.ps1`。

---

## 验证安装

在项目目录下运行（用 `python` 而不是 `pythonw`，才能看到控制台输出）：

```powershell
python boot_claim.py
```

正常时打印一行 JSON，且 `"result": "DONE"`。登录了两个版本时 `accounts` 里会有
`"edition": "cn"` 与 `"edition": "ai"` 两条记录。退出码 `echo $LASTEXITCODE` 为 `0`。

再离线验证脚本自身是否完好（不联网、不读真实凭据）：

```powershell
python selftest.py
```

末尾应显示 `Ran 85 tests ... OK`、退出码 0。

检查开机启动项（可选）：

```powershell
Get-Content "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\WorkBuddy 自动签到.lnk" -ErrorAction SilentlyContinue | Out-Null
Test-Path "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\WorkBuddy 自动签到.lnk"
```

或直接看 `python boot_claim.py` 输出里的 `autostart` 字段：`ok` 表示已指向当前位置。

---

## 日常使用

**开机自动**：不需要任何操作。登录 Windows 后自动跑一次，网络正常时几秒内结束。
结果看 `signin.log` 最后一行。

**手动补领**（当天没重启、或开机时没登录上）：

```powershell
python boot_claim.py
```

- 结果同时打印到控制台并追加到 `signin.log`
- 重复运行是安全的：已领过会得到「今日已领取」（`ALREADY`）

**换了账号**：无需改任何配置。在桌面端登录新账号后，下次运行（手动或开机）领的就是新账号；
国内版与国际版各认各的当前登录。

**只想临时领某一份凭据**（例如同一版本登录过两个账号、想单独跑旧账号）：

```powershell
$env:WORKBUDDY_AUTH_FILE = "C:\path\to\workbuddy-desktop.info"
python boot_claim.py
Remove-Item Env:\WORKBUDDY_AUTH_FILE
```

设置 `WORKBUDDY_AUTH_FILE` 后，`boot_claim.py` 也只处理这一份凭据；它属于哪个版本由凭据内容
（`auth.domain` / `auth.endpoint`）判定，读不出来时按文件名判断（`…-ai.info` 为国际版）。

**只查状态、不领取**：

```powershell
python signin.py status
```

`status` 成功时直接打印服务端原始响应（`step` / `http` / `body`），可据此确认当前账号今天是否已签。

---

## 命令参考

### `boot_claim.py` —— 正式入口

```powershell
python boot_claim.py
```

| 行为 | 说明 |
|---|---|
| 启动项 | 先自愈开机启动项（`WORKBUDDY_NO_AUTOSTART=1` 可关闭） |
| 读取凭据 | 按版本分组，组内最近写入的在前；组顺序固定国内版 → 国际版 |
| 没有凭据 | 先等 `WORKBUDDY_LIVE_WAIT_SECONDS`（默认 300 秒）看是否出现登录，超时写 `NO_ACCOUNTS` |
| 领取 | 每个版本当前登录一次；同一版本的较早副本只在最近那份被服务端拒绝时才会改试 |
| 401 等待 | 最近写入的凭据返回 401 时，轮询其文件修改时间，等客户端续期后补试一次（受同一个等待秒数约束） |
| 结束 | 写一行汇总 JSON 到 `signin.log`；有控制台时再打印一遍 |
| 退出码 | `0` 全部完成；`1` 有账号未完成；`2` 脚本异常 |

`pythonw boot_claim.py` 是无窗口形式（开机自启用的就是它），只写日志、不打印。

### `signin.py` —— 单份凭据调试命令

```powershell
python signin.py <命令>
```

| 命令 | 作用 | 网络 | 退出码 0 的条件 |
|---|---|---|---|
| `status` | 查询最近写入那份凭据的签到状态，打印服务端原始响应 | 需要 | 查询成功（`_api_json_success`） |
| `claim` | 领取签到（幂等），输出含 `result`: `CLAIMED` / `ALREADY` | 需要 | 领取成功或今日已签 |
| `all` | 先查状态再领取；查状态失败则停止，不领；日志里写两行 | 需要 | 领取成功或今日已签 |
| `doctor` | 离线检查凭据格式与解密能力，**不解密、不联网** | 不需要 | `result`: `AUTH_READY` |
| `help`（或无参数） | 打印帮助；不写日志 | 不需要 | 总是 0 |

要点：

- `signin.py` 的每条命令**只处理一份凭据**：默认是磁盘上最近写入的那份桌面端凭据，
  设置了 `WORKBUDDY_AUTH_FILE` 时只用指定的那一份
- 命令不接受多余参数；未知命令返回 `ERROR`（退出码 2）
- `status` **成功**时的输出没有 `result` 字段（就是原始响应）；失败时才带 `result` 标签。
  `all` 中「查状态」那一步同理，最终以领取步骤的 `result` 为准
- `all` 会把「查状态」与「领取」两步各写一行日志（`steps[:-1]` 与最终结果）
- `doctor` 的输出示例（明文凭据）：
  `{"result": "AUTH_READY", "credential_format": "plaintext", "needs_attention": false, "report": "本地凭据格式有效；未验证服务端登录状态", "online_checked": false, "command": "doctor"}`；
  加密凭据（`sym-v1`）还会带上 `runtime`、`electron_version`、`versioned_runtime`、`client_version`

### `selftest.py` —— 离线自检

```powershell
python selftest.py              # 全部 85 个用例
python selftest.py -k claim     # 只跑名字含 claim 的用例（支持其余 unittest 参数）
```

不联网、不读真实凭据、不需要安装 WorkBuddy；退出码 `0` 全部通过，`1` 有失败。
改过 `signin.py` / `boot_claim.py` 后建议先跑一遍再使用。

---

## 运行流程

`boot_claim.py` 的一次完整运行：

1. **单实例锁**：尝试锁定项目目录下的 `.boot-claim.lock`；已被占用时写
   `{"result": "SKIPPED", ...}` 并返回 0
2. **自愈启动项**：`ok`（已正确）/ `created`（新建）/ `repaired`（重写指向失效的）/
   `failed` / `disabled`（`WORKBUDDY_NO_AUTOSTART`）/ `unavailable`（找不到启动文件夹）
3. **枚举凭据**：扫描 [凭据位置](#凭据位置与解密)，按 `edition` 分组：
   - `edition` 由凭据内容判定：`auth.domain == "www.workbuddy.ai"` 或 `auth.endpoint` 主机为
     `www.workbuddy.ai` → `ai`；否则 `cn`。读不出内容时，文件名 `workbuddy-desktop-ai.info` → `ai`，其余 → `cn`
   - 启动该次运行的网络预算时钟（`WORKBUDDY_BUDGET_SECONDS`，默认 420 秒）
4. **每个版本组领取**（`claim_group`）：
   1. 取组内最近写入的凭据，调用 `signin._run_one_account("claim", path)`，外层按
      [重试规则](#重试与等待规则)最多跑 3 轮
   2. 结果为终态（`CLAIMED` / `ALREADY`）→ 结束该组
   3. 否则，若属于凭据类拒绝（`AUTH_REJECTED` / `AUTH_ERROR` / `NO_SESSION` / `FORBIDDEN` /
      `MISSING` / `UID_MISMATCH` / `RUNTIME_NOT_FOUND` / `ERROR` …），依次改试组内更早的副本；
      被放弃的副本记入该账号的 `fallbacks`
   4. 最近写入的那份曾返回 HTTP 401 且该组仍非终态 → 记入 `watchers`：每 5 秒轮询它的 mtime，
      客户端续期重写文件后，重新跑一次 `claim_group`（只补试一次，受等待秒数与总预算约束）
5. **汇总**（`summarize`）：生成一行 JSON 写入 `signin.log`；有控制台时同时打印
6. **退出**：`DONE` 返回 0，否则返回 1；未捕获异常写一条 `ERROR` 记录并返回 2

---

## 日志与退出码

### 日志位置

- 默认：脚本同目录的 `signin.log`（UTF-8，每行以 `[YYYY-MM-DD HH:MM:SS] ` 开头，后接一个 JSON 对象）
- 环境变量 `WORKBUDDY_SIGNIN_LOG` 可改路径；该路径不可写时回退到脚本同目录
- 除 `signin.py help` 外，每次运行（含失败、崩溃、参数错误、已停用命令）都会追加至少一行
- 无窗口运行时日志是唯一记录；脚本自身启动失败（如 `signin.py` 丢失）也会先写一行 `ERROR`
- `.gitignore` 已忽略 `signin.log`

### 示例

今天两个版本都已领过（真实样例）：

```text
[2026-12-28 12:21:05] {"result": "DONE", "step": "boot-claim", "accounts": [{"edition": "cn", "uid": "912c1dde…", "auth_file": "workbuddy-desktop.info", "state": "ALREADY", "code": 0, "credits_gained": null, "report": "今日已领取"}, {"edition": "ai", "uid": "58cee165…", "auth_file": "workbuddy-desktop-ai.info", "state": "ALREADY", "code": 0, "credits_gained": null, "report": "今日已领取"}], "state": "ALREADY", "code": 0, "credits_gained": null, "autostart": "ok", "report": "国内版 912c1dde…：今日已领取；国际版 58cee165…：今日已领取", "needs_attention": false}
```

当天真正领到积分的一次（各账号 `state` 为 `CLAIMED`，`credits_gained` 为实发数，顶层是求和）：

```text
[2026-12-28 08:47:08] {"result": "DONE", "step": "boot-claim", "accounts": [{"edition": "cn", "uid": "912c1dde…", "auth_file": "workbuddy-desktop.info", "state": "CLAIMED", "code": 0, "credits_gained": 100, "report": "签到完成（+100）"}, {"edition": "ai", "uid": "58cee165…", "auth_file": "workbuddy-desktop-ai.info", "state": "CLAIMED", "code": 0, "credits_gained": 25, "report": "签到完成（+25）"}], "state": "CLAIMED", "code": 0, "credits_gained": 125, "autostart": "ok", "report": "国内版 912c1dde…：签到完成（+100）；国际版 58cee165…：签到完成（+25）", "needs_attention": false}
```

### 顶层字段（`boot_claim.py`）

| 字段 | 含义 |
|---|---|
| `result` | `DONE` 全部账号完成 / `PARTIAL` 有账号未完成 / `SKIPPED` 已有实例在跑 / `NO_ACCOUNTS` 没找到凭据 / `ERROR` 脚本异常 |
| `step` | 固定 `boot-claim`（`ERROR` 也可能是） |
| `accounts` | 每个账号一条，顺序固定国内版在前、国际版在后 |
| `state` | 全部完成：本次有实领为 `CLAIMED`，否则 `ALREADY`；未全部完成：有 `DEFERRED` 则 `DEFERRED`，否则 `FAILED` |
| `code` | 全部完成 `0`；否则各账号返回码的最大值（至少 `1`） |
| `credits_gained` | 各账号本次实发积分之和；没有任何实领时为 `null` |
| `autostart` | `ok` / `created` / `repaired` / `failed` / `disabled` / `unavailable`（`SKIPPED` 时无此字段） |
| `report` | 人话结论；单账号时原样，多账号时「国内版 uid：…；国际版 uid：…」 |
| `needs_attention` | 等价于「有账号未完成」 |
| `looked_in` | 仅 `NO_ACCOUNTS`：检查过的凭据路径列表或 `WORKBUDDY_AUTH_FILE` 指定的路径 |
| `update_hint` | 未完成时附带：凭据类问题去桌面端重新登录，网络类稍后重跑 |
| `refresh_error` / `error` | 等待续期或领取阶段的原始错误字符串（有才出现） |

### `accounts[]` 字段

| 字段 | 含义 |
|---|---|
| `edition` | `cn` 国内版 / `ai` 国际版（WorkBuddy AI） |
| `uid` | 账号 uid 前 8 位 + `…`；读不出时为 `null` |
| `auth_file` | 本次使用的凭据文件名（如 `workbuddy-desktop.info`、`workbuddy-desktop-ai.info`） |
| `state` | `CLAIMED`（本次领到）/ `ALREADY`（今日已领）/ `DEFERRED`（服务端处理中，回查仍未签）/ `FAILED` |
| `code` | 该账号返回码：`0` 成功、`1` 未完成、`2` 异常 |
| `credits_gained` | 该账号本次实发积分；非 `CLAIMED` 时为 `null` |
| `report` | 该账号的结论或失败原因 |
| `fallbacks` | 改试过同版本较早副本时出现：被放弃副本的 `uid` / `auth_file` / `state` / `report` |

### `signin.py` 输出字段

| 字段 | 含义 |
|---|---|
| `command` | 产生这行日志的命令名（`boot_claim.py` 写日志时用 `silent-*`，不出现该字段） |
| `uid_hint` | 账号 uid 前 8 位 + `…`（`doctor` 除外） |
| `step` | `status` / `claim` / `回查签到状态` 等 |
| `http` | HTTP 状态码，或伪码 `-1` 网络不可达、`-2` 时间预算耗尽 |
| `body` | 服务端原始响应（`status` / `claim`） |
| `recheck` | 仅 429「请求处理中」时：回查签到状态的结果 |
| `reason` | `AUTH_ERROR` 时的固定原因码（`INVALID_FORMAT`、`UID_MISMATCH`、`UNSUPPORTED_ENVELOPE`、`RUNTIME_NOT_FOUND`、`INVALID_RUNTIME_PATH`、`RUNTIME_UNAVAILABLE`、`KEY_MISMATCH`、`DECRYPT_FAILED`、`HELPER_TIMEOUT`、`HELPER_PROTOCOL`） |
| `config_warning` | 环境变量配置非法时的告警文本 |
| `needs_attention` | 是否需人工处理 |
| `update_hint` | 需人工处理时的处理提示 |

### `result` 取值速查

| `result` | 出现场景 | 含义 |
|---|---|---|
| `DONE` / `PARTIAL` | `boot_claim.py` | 全部完成 / 有账号未完成 |
| `SKIPPED` | `boot_claim.py` | 已有领取进程在跑，本次跳过（退出码 0） |
| `NO_ACCOUNTS` | 两者 | 找不到任何可用凭据（`looked_in` 列出检查过的路径） |
| `CLAIMED` | `signin.py claim` / `all` | 本次领取成功 |
| `ALREADY` | `signin.py claim` / `all` | 今日已签（含回查到已签的 429） |
| `DEFERRED` | `signin.py claim` / `all` | 服务端 429 处理中，3 秒后回查仍未签，本轮未确认 |
| `NETWORK` / `TIMEOUT` | 两者 | 网络不可达 / 时间预算耗尽 |
| `SERVER_ERROR` | `signin.py` | 服务端 HTTP ≥ 500 |
| `AUTH_REJECTED` / `FORBIDDEN` | `signin.py` | HTTP 401 / 403；不能仅凭 403 断定登录过期 |
| `AUTH_ERROR` | `signin.py` | 本地凭据/运行时错误，见 `reason` |
| `NO_SESSION` | `signin.py` | 凭据里缺少 `auth` / `account` / `accessToken` / `uid` |
| `MISSING` | `signin.py` | 凭据文件在调用时不存在 |
| `ERROR` | 两者 | 脚本异常、凭据文件损坏/非法 JSON、服务端明确业务拒绝、参数错误 |
| `AUTH_READY` | `signin.py doctor` | 本地凭据格式有效（未验证服务端） |
| `REMOVED` | `signin.py` | 调用了已停用/已移除的命令或参数，未发请求 |
| `HELP` | `signin.py help` | 帮助（无 `command` 字段，不写日志） |
| `UNKNOWN` | `signin.py` | 回查状态响应缺失或无法识别 |
| `OK` | — | 内部占位值，正常命令路径不会出现 |

### 退出码

| 值 | `boot_claim.py` | `signin.py` |
|---|---|---|
| `0` | 所有账号 `CLAIMED` 或 `ALREADY`（以及 `SKIPPED`） | 命令成功（`status` 查询成功、`claim`/`all` 领取或已签、`doctor` 为 `AUTH_READY`、`help`） |
| `1` | 有账号未完成（`PARTIAL` / `NO_ACCOUNTS`） | 未完成：`NO_ACCOUNTS`、凭据错误、认证拒绝、网络/预算/业务失败、`DEFERRED` |
| `2` | 脚本异常（`ERROR`） | 参数错误、未知命令、已停用/已移除命令、凭据文件读取出错、未捕获异常 |

---

## 重试与等待规则

### 请求层（`signin.py`）

| 失败 | 退避节奏 | 说明 |
|---|---|---|
| 网络不可达 / 超时（`-1`） | 5、15、30、60、90 秒 | 最多 6 次尝试，专治开机后网络几十秒才就绪 |
| 服务端 HTTP ≥ 500 | 3、10 秒 | 最多 3 次尝试 |
| 4xx | 不重试 | 业务规则或参数问题；401/403 另见凭据处理 |
| 时间预算耗尽（`-2`） | 不重试 | 剩余预算 ≤ 1 秒不再发请求；重试前要求剩余预算 > 间隔 + 30 秒 |

- 领取（`POST daily-checkin`）与查状态（`POST checkin-activity-status`）都按上表重试，
  幂等性由服务端保证；429「请求处理中」不是普通失败——等待 3 秒后回查，
  已签记 `ALREADY`，仍未签记 `DEFERRED`（本轮不重复提交）
- 时间预算：`WORKBUDDY_BUDGET_SECONDS`，默认 420 秒，上限 540 秒，覆盖一次运行中的全部请求与退避

### 外层（`boot_claim.py`）

| 情形 | 行为 |
|---|---|
| 网络 / 5xx 等可重试失败 | 每轮之间等 15 秒、45 秒，最多 3 轮；整个脚本最长占用 480 秒，超时不再安排下一轮 |
| 凭据类拒绝（`AUTH_REJECTED` 401、`FORBIDDEN` 403、`AUTH_ERROR`、`NO_SESSION`、`MISSING`、`ERROR` …） | 不重试；先改试同版本较早副本，全部被拒才记 `FAILED` |
| 最近写入的凭据 HTTP 401 且该组仍未完成 | 等客户端续期：每 5 秒看它的 mtime 是否变化，最多 `WORKBUDDY_LIVE_WAIT_SECONDS`（默认 300 秒）；变化后补试一次 |
| `DEFERRED` / `TIMEOUT` | 不重试，留给下次运行 |
| 一份凭据都没有 | 每 5 秒轮询一次，最多等 `WORKBUDDY_LIVE_WAIT_SECONDS` |
| 账号之间 | 彼此独立：一个失败不会中断另一个；被拒账号的等待与补试在其它账号跑完后统一进行 |

---

## 环境变量

全部可选：

| 变量 | 作用 | 默认 / 取值 |
|---|---|---|
| `WORKBUDDY_AUTH_FILE` | 指定唯一一份凭据文件；设置后 `boot_claim.py` 也只领这一个账号 | 自动探测 |
| `WORKBUDDY_EXE` | 指定用于解密凭据的客户端可执行文件 | 自动按版本探测 |
| `WORKBUDDY_SIGNIN_LOG` | 日志路径 | 脚本同目录 `signin.log`；不可写时回退 |
| `WORKBUDDY_BUDGET_SECONDS` | 单次运行网络请求时间预算（秒） | 默认 `420`；上限 `540`、必须为正数，非法值回落或夹紧并输出 `config_warning` |
| `WORKBUDDY_LIVE_WAIT_SECONDS` | 两处等待的秒数：没有凭据时等登录、401 时等客户端续期 | 默认 `300`；范围 `0`–`3600`；`0` 表示不等；非法值回落 300 |
| `WORKBUDDY_NO_AUTOSTART` | 设为 `1`/`true`/`yes`/`on` 时不再检查或创建开机启动项 | 未设置（自愈开启） |

PowerShell 里临时设置：`$env:WORKBUDDY_LIVE_WAIT_SECONDS = "0"; python boot_claim.py`，
用完 `Remove-Item Env:\WORKBUDDY_LIVE_WAIT_SECONDS`。

---

## 凭据位置与解密

按以下顺序探测（存在即用；`boot_claim.py` 按版本分组，`signin.py` 取最近写入的一份）：

| 平台 | 路径 | 对应客户端 |
|---|---|---|
| Windows | `%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\workbuddy-desktop.info` | 国内版桌面端 |
| Windows | `%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\workbuddy-desktop-ai.info` | 国际版 WorkBuddy AI |
| Windows | `%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\Tencent-Cloud.coding-copilot.info` | CodeBuddy CLI / 插件 |
| macOS | `~/Library/Application Support/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop.info` | 桌面端 |
| Linux | `$XDG_DATA_HOME/CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info` | CodeBuddy CLI |
| Linux | `~/.config/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop.info` | 旧路径，保留 |
| 兜底 | `~/.workbuddy/auth/workbuddy-desktop.info` | 兼容路径 |

- **接口地址**：优先用凭据里的 `auth.endpoint`（必须是 https、无账号密码/查询串/片段）；
  否则国内版 `https://copilot.tencent.com`、国际版 `https://www.workbuddy.ai`
- **加密信封**：`sym-v1` 格式的令牌由客户端运行时解密——脚本以 `ELECTRON_RUN_AS_NODE=1`
  启动对应版本的 `WorkBuddy.exe`（国际版为 `WorkBuddyAI.exe`），通过 stdin/stdout 跑一段
  固定的受限 JS（仅 `decrypt` / `probe` 两种操作）。密钥不出客户端运行时，脚本内不含任何密钥，
  明文令牌只在内存里，不落盘、不打印
- 客户端运行时查找：`WORKBUDDY_EXE` 显式指定时优先；否则按安装目录
  （`%LOCALAPPDATA%\Programs`、`ProgramFiles`、`ProgramFiles(x86)`）与注册表卸载项，
  找与凭据**同版本**的客户端（两版互不回退）。安装目录下有 `versions` 子目录时，
  按 `activation.record` 或版本号从高到低选择 `WorkBuddy-app.exe` / `WorkBuddyAI-app.exe`
- 令牌续期由桌面端自己完成，脚本只读凭据文件

---

## 离线自检

`selftest.py` 用假网络层（按脚本喂入 HTTP 响应）与假解密助手，把 `signin.py` / `boot_claim.py`
的全部分支离线跑一遍：

```powershell
python selftest.py
```

覆盖范围：命令行参数（含已移除参数与停用命令）、`status` / `claim` / `all` / `doctor` 的成功与失败、
网络与 5xx 重试、预算裁剪、429 回查、加密凭据与运行时探测、国内版与国际版各领一次、
同版本副本回退、401 等待续期、开机启动项自愈、单实例锁、日志脱敏、时间预算解析、JSON 损坏等。

- 不联网、不需要登录凭据、不需要安装 WorkBuddy
- 退出码：`0` 全部通过，`1` 有失败

---

## 排错

| 现象 | 原因与处理 |
|---|---|
| `NO_ACCOUNTS` | 没找到桌面端凭据，且等待期内也没有出现登录。先在对应客户端登录，再手动运行 `python boot_claim.py`；或用 `WORKBUDDY_AUTH_FILE` 指定文件 |
| 某账号 `FAILED`，`report` 为 `服务端拒绝认证（HTTP 401）` | 磁盘上的令牌被服务端拒绝，等待期内客户端没续期、同版本也没有可用的较早副本。打开该版本桌面端确认仍处于登录状态，再手动运行一次 |
| 国内版成功、国际版失败（或相反） | 两账号各自独立判定，按 `accounts` 中失败那条的 `report` 处理 |
| 账号带 `fallbacks` | 正常：最近写入的凭据被拒，已改试同版本较早副本；`uid` / `auth_file` 是最终采用的那份 |
| `AUTH_ERROR`，`reason`: `RUNTIME_NOT_FOUND` / `INVALID_RUNTIME_PATH` | 找不到用于解密的客户端程序。确认对应版本已安装，或用 `WORKBUDDY_EXE` 指定可执行文件 |
| `AUTH_ERROR`，`reason`: `KEY_MISMATCH` / `DECRYPT_FAILED` | 凭据与所选客户端运行时不匹配或文件不完整。用 `WORKBUDDY_EXE` 指定写出该凭据的客户端，或重新登录 |
| `AUTH_ERROR`，`reason`: `UNSUPPORTED_ENVELOPE` | 客户端换了加密格式，脚本需要更新；重新登录不会改变加密格式 |
| `NETWORK` / `TIMEOUT` | 开机时网络未就绪或预算耗尽；外层已重试 3 轮。仍失败则记 `PARTIAL`，稍后手动运行一次 |
| `SERVER_ERROR` | 服务端 5xx，请求层已补试；仍失败会记 `PARTIAL`，稍后重跑 |
| `DEFERRED` | 服务端 429「请求处理中」，回查仍未签到；脚本本轮不重复提交，下次运行再查 |
| `SKIPPED` | 已有一个领取进程在跑，本次跳过 |
| 开机后没有新的日志行 | 手动运行 `python boot_claim.py`，看 `autostart`：`created` / `repaired` 即已修复；`disabled` 说明设了 `WORKBUDDY_NO_AUTOSTART`。再到「任务管理器 → 启动应用」确认 `WorkBuddy 自动签到` 没被禁用 |
| 日志里 `result: ERROR` / `脚本运行异常（…）` | 脚本自身崩溃，括号里是异常类型与原因；`启动失败：无法加载 signin.py` 表示 `signin.py` 丢失或损坏 |
| 安装脚本找不到 `pythonw.exe` | 安装 Python 3 并勾选 Add to PATH，或填 `$ManualPythonw`；脚本会自动跳过商店的 0 字节占位别名 |
| 安装脚本报 `Unexpected token` / 中文乱码 | `.ps1` 必须保存为 **UTF-8 with BOM**（见「安装」） |
| 用了旧命令报 `REMOVED` / 参数报 `ERROR` | 见「[它做什么 / 不做什么](#它做什么--不做什么)」中的停用命令与已移除参数列表；改用 `boot_claim.py` / `signin.py status\|claim\|all\|doctor` |

排查最快的三条：

```powershell
python signin.py doctor                       # 离线检查凭据格式与解密能力（不联网、不解密）
python signin.py status                       # 看最近写入那份凭据的原始状态响应
python boot_claim.py                          # 完整跑一次，看控制台输出与 signin.log 最后一行
```

---

## 已知限制

- **每个版本只领当前登录的一个账号**。同一版本在同一台机器上只保留一份当前登录；
  想领同版本的另一个账号，需要那个账号在客户端登录后再跑一次，或用 `WORKBUDDY_AUTH_FILE` 指定其凭据文件
- **只在开机登录时自动触发一次**，没有定时任务；当天没重启就不会自动签到，手动运行 `python boot_claim.py` 即可
- 开机时若客户端尚未启动或尚未登录，最多等 `WORKBUDDY_LIVE_WAIT_SECONDS`（默认 300 秒）；
  超时则本次跳过，之后登录需手动补领
- 仅 Windows 提供开机自启；`signin.py` 调试命令可在 macOS / Linux 运行
- 签到接口由桌面端行为分析得到，非公开文档；WorkBuddy 客户端或服务端改版后可能失效
- 自检套件验证的是脚本内部逻辑，服务端策略、账号风控、活动规则变化无法在离线自检中覆盖

---

## 目录结构

```text
workbuddy-auto-signin/
├─ boot_claim.py              开机自启入口：自愈启动项、按版本分组读凭据、逐账号领取、汇总、退出
├─ signin.py                  凭据解密、签到接口、调试命令（status / claim / all / doctor / help）
├─ selftest.py                离线自检套件（85 个用例，假网络 + 假解密助手）
├─ install-windows.ps1        安装：写一个开机启动快捷方式（UTF-8 with BOM）
├─ uninstall-windows.ps1      卸载：删掉那个快捷方式（UTF-8 with BOM）
├─ README.md                  本文
├─ LICENSE                    MIT
└─ .gitignore
```

运行后在本目录生成、不属于仓库的内容：

```text
├─ signin.log                 运行日志（UTF-8，每次运行追加一行 JSON）
├─ .boot-claim.lock           单实例锁（进程退出自动释放）
└─ __pycache__/               Python 字节码缓存
```

---

## 迁移、改名与卸载

**移动 / 改名目录**：目录被移动或改名后，在新位置运行一次 `python boot_claim.py`：
它会发现启动项指向旧位置（`autostart: repaired`）并按当前路径重写；
或者重新运行 `install-windows.ps1`。若旧目录已被直接删除，开机时快捷方式找不到目标，
这时只能靠上面两种方式之一重新注册。

**卸载开机自启**：

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall-windows.ps1
```

- 只删除「启动」文件夹里的 `WorkBuddy 自动签到.lnk`，不动脚本、登录态、`signin.log`、注册表和环境变量
- 若提示拒绝访问（`0x80070005`），用安装时的同一 Windows 账号以管理员身份重跑，或手动删除该快捷方式
- 想彻底清除：卸载后删除整个目录即可
- 恢复：重新运行 `install-windows.ps1`

---

## 安全说明

- **只读凭据**：只读取桌面端自己写出的登录文件，不改写、不备份、不复制；令牌续期由客户端完成
- **不打印令牌**：日志只含账号 uid 前 8 位、签到状态与积分；输出经脱敏处理，已知形态的令牌即使出现在响应里也会被替换成 `[REDACTED]`
- **密钥只在客户端运行时内**：脚本以 `ELECTRON_RUN_AS_NODE=1` 调用本机客户端做受限解密，脚本和日志里不含密钥或明文令牌
- **无外部依赖**：只用 Python 标准库；安装脚本只写一个快捷方式，不注册计划任务
- **本地数据**：`signin.log`、`.boot-claim.lock`、`__pycache__/` 被 `.gitignore` 忽略；分享前请留意日志里的 uid 片段
- 仅用于本人账号的每日签到；请自行确认符合 WorkBuddy 的活动规则与使用条款

---

## 许可

MIT，见 [LICENSE](LICENSE)。
