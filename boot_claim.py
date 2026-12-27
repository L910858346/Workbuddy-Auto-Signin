#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""boot_claim.py — 开机自启的一次性签到领取（每个版本客户端当前登录的账号各领一次）

运行链路只有这一条：
  开机（登录）后自动运行一次
    → 读取 WorkBuddy 桌面端的登录凭据：国内版客户端与国际版客户端
      （WorkBuddy AI）各写一份，每个版本取最近写入的那份
      （开机时还没登录就先等一会儿，登录出现即接上，最多等 5 分钟）
    → 逐个账号领取每日签到
    → 每个账号都拿到「签到完成」或「今日已领取」
    → 进程自行退出（不留窗口、不常驻）

账号范围：装了国内版与国际版两个客户端、各登录一个账号时，两个账号都会签到；只装一个
客户端（只有一份凭据）时行为与单个账号完全一样。同一版本若出现多份凭据文件（新旧
版本客户端写在 different 位置），只认最近写入的那份，它被服务端拒绝（401/403，多半是
过期登录）时才改试较早的副本。某个账号被拒（多半是它的客户端还没启动续期）不影响其它
账号领取；被拒的账号等客户端续期后最多补试一次。

不包含：
  * 定时触发器：只由「启动」文件夹在开机登录时启动一次；
  * 账号清单 / 绑定：没有账号列表，每个版本只认桌面端当前登录的那个账号；
  * 成长中心：礼物、任务、盲盒、兑换、抽奖、补登，一个请求都不发；
  * 轮询：跑完就结束，没有下一轮。

用法：
  pythonw boot_claim.py      # 开机自启（无窗口，结果写 signin.log）
  python  boot_claim.py      # 手动验证（结果同时打到控制台）

日志：每次运行都会在 signin.log 追加一行 JSON（accounts 列表里每个账号一项），
脚本自身崩溃时也会写入一条 ERROR。
退出码：0 = 所有账号都签到完成或今日已领取；1 = 有账号未完成；2 = 脚本异常。
"""

import json
import os
import subprocess
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def log_raw(payload):
    """不依赖 signin 的兜底写日志：脚本自身启动失败或崩溃时也要留下一条记录。"""
    line = "[%s] %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                          json.dumps(payload, ensure_ascii=False))
    default_log = os.path.join(HERE, "signin.log")
    for path in (os.environ.get("WORKBUDDY_SIGNIN_LOG") or default_log, default_log):
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(line)
            return True
        except Exception:
            continue
    return False


try:
    import signin  # noqa: E402  （同目录，复用其凭据解密与签到接口实现）
except Exception as exc:  # 加载失败：没有 signin 也要把失败原因写进日志
    log_raw({"result": "ERROR", "step": "boot-claim", "needs_attention": True,
             "report": "启动失败：无法加载 signin.py（%s: %s）"
                       % (type(exc).__name__, str(exc)[:200])})
    sys.exit(2)

LOCK_PATH = os.path.join(HERE, ".boot-claim.lock")
TERMINAL_STATES = ("CLAIMED", "ALREADY")
MAX_ROUNDS = 3                 # 网络类失败最多跑几轮
RETRY_WAIT_SECONDS = (15, 45)  # 每轮之间等多久，按轮次取值
TOTAL_DEADLINE_SECONDS = 480   # 整个脚本最长占用

# 凭据本身被拒/损坏：重试多少次都一样，只有换同一版本的较早副本才可能通
CREDENTIAL_REJECTED_RESULTS = (
    "AUTH_REJECTED", "AUTH_ERROR", "AUTH_REQUIRED", "NO_AUTH", "NO_SESSION",
    "FORBIDDEN", "EXPIRED", "MISSING", "UID_MISMATCH", "RUNTIME_NOT_FOUND", "ERROR",
)
# 不重试的失败：凭据类（换凭据才有意义）、业务错误（400 活动未开始等，重试答案不变）、
# 预算耗尽（再试也发不出请求）、服务端处理中（429 回查仍未签：服务端明确要求勿重复操作，
# 再提交同一笔只会再吃一个 429）。网络与 5xx 才由 boot_claim 再跑几轮。
NON_RETRYABLE_RESULTS = CREDENTIAL_REJECTED_RESULTS + ("TIMEOUT", "DEFERRED")

AUTOSTART_NAME = "WorkBuddy 自动签到.lnk"   # 与 install-windows.ps1 写的文件名一致

# 客户端版本：国内版（www.workbuddy.cn）与国际版（WorkBuddy AI，www.workbuddy.ai）。
# 每个版本客户端各有一份当前登录，各领一次；汇报顺序固定为国内版在前。
EDITION_LABELS = {"cn": "国内版", "ai": "国际版"}
EDITION_ORDER = ("cn", "ai")


def edition_label(edition):
    return EDITION_LABELS.get(edition or "", "未知版本")


def _autostart_disabled():
    return (os.environ.get("WORKBUDDY_NO_AUTOSTART") or "").strip().lower() in ("1", "true", "yes", "on")


def _startup_dir():
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    path = os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", "Startup")
    return path if os.path.isdir(path) else None


def _pythonw():
    """优先用同目录的 pythonw.exe：开机自启要无窗口，python.exe 会弹黑框。"""
    candidate = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "pythonw.exe")
    return candidate if os.path.isfile(candidate) else os.path.abspath(sys.executable)


def autostart_state():
    """返回 (状态, 说明)。状态：ok / missing / stale / unavailable。

    .lnk 里记录的是 pythonw 与 boot_claim.py 的绝对路径，直接查这两个字符串即可判断
    它是否还指向当前位置——目录改名或移动后就能自愈。
    """
    startup = _startup_dir()
    if not startup:
        return "unavailable", "找不到当前用户的「启动」文件夹"
    link = os.path.join(startup, AUTOSTART_NAME)
    if not os.path.isfile(link):
        return "missing", "启动项不存在"
    try:
        with open(link, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        return "stale", "启动项读不了（%s）" % type(exc).__name__
    # .lnk 里的长路径按 UTF-16 存；pythonw 那一侧 Windows 常存成相对路径，
    # 所以只核对"脚本绝对路径"和"用的是 pythonw.exe"，不比对完整目标路径。
    if os.path.abspath(__file__).encode("utf-16-le") not in raw:
        return "stale", "启动项指向别的目录，需按当前位置重写"
    if b"pythonw.exe" not in raw and "pythonw.exe".encode("utf-16-le") not in raw:
        return "stale", "启动项用的是 python.exe（会弹黑框），需改成 pythonw.exe"
    return "ok", "启动项已指向当前位置"


def create_autostart():
    """写（或覆盖）开机启动快捷方式。返回 (是否成功, 说明)。

    用 PowerShell 的 WScript.Shell 建 .lnk：与手工安装脚本完全同款，
    不需要额外依赖；失败只记录，不影响本次签到。
    """
    startup = _startup_dir()
    if not startup:
        return False, "找不到「启动」文件夹"
    link = os.path.join(startup, AUTOSTART_NAME)

    def ps_quote(value):
        return "'%s'" % str(value).replace("'", "''")

    command = (
        "$ErrorActionPreference='Stop';"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s);"
        "$s.TargetPath=%s;"
        "$s.Arguments=%s;"
        "$s.WorkingDirectory=%s;"
        "$s.WindowStyle=7;"
        "$s.Description='WorkBuddy 开机一次性领取签到（领取当前登录账号后自动退出）';"
        "$s.Save()" % (
            ps_quote(link), ps_quote(_pythonw()),
            ps_quote('"%s"' % os.path.abspath(__file__)), ps_quote(HERE))
    )
    try:
        finished = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-Command", command],
            capture_output=True, timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return False, "创建启动项失败（%s）" % type(exc).__name__
    if finished.returncode != 0:
        detail = finished.stderr.decode("utf-8", "replace").strip()[:160]
        return False, "创建启动项失败（powershell 退出码 %s）%s" % (finished.returncode, detail)
    state, _ = autostart_state()
    return (state == "ok"), ("已写入启动项" if state == "ok" else "写入后仍未生效")


def ensure_autostart():
    """确保开机自启指向当前目录：缺了就建，指向别处就重写，已正确则不动。"""
    if _autostart_disabled():
        return "disabled"
    state, _ = autostart_state()
    if state == "ok":
        return "ok"
    if state == "unavailable":
        return "unavailable"
    ok, _ = create_autostart()
    if not ok:
        return "failed"
    return "created" if state == "missing" else "repaired"


def _live_wait_seconds():
    """当前登录账号被拒时，最多等多久让客户端续期；WORKBUDDY_LIVE_WAIT_SECONDS=0 表示不等。"""
    try:
        return min(3600, max(0, int(os.environ.get("WORKBUDDY_LIVE_WAIT_SECONDS", "300"))))
    except ValueError:
        return 300


LIVE_WAIT_SECONDS = _live_wait_seconds()
LIVE_POLL_SECONDS = 5


def acquire_single_instance():
    """同一时间只允许一个领取进程；进程退出（含崩溃）时锁由系统自动释放。"""
    try:
        handle = open(LOCK_PATH, "a+")
    except OSError:
        return True, None  # 目录不可写时不阻断领取，宁可跑也不要静默跳过
    try:
        import msvcrt
    except ImportError:  # 非 Windows：本机部署用不到，直接放行
        handle.close()
        return True, None
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        return True, handle
    except OSError:
        handle.close()
        return False, None


def _recheck_dict(out):
    """领取结果里附带的那次"回查签到状态"的汇报（没有则 None）。

    signin.py 现在把回查结果存成 dict；旧版本存 (code, dict) 元组，两种都兼容。
    """
    recheck = out.get("recheck") if isinstance(out, dict) else None
    if isinstance(recheck, dict):
        return recheck
    if isinstance(recheck, (tuple, list)) and len(recheck) > 1 and isinstance(recheck[1], dict):
        return recheck[1]
    return None


def _http_of(out):
    """真正决定结果的那次请求的 HTTP 码：回查失败时以回查为准（领取请求本身可能已返回 429）。"""
    recheck = _recheck_dict(out)
    if recheck is not None and recheck.get("http") is not None:
        return recheck["http"]
    return out.get("http") if isinstance(out, dict) else None


def _result_of(out):
    recheck = _recheck_dict(out)
    if isinstance(out, dict) and out.get("result"):
        return out["result"]
    if recheck is not None and recheck.get("result"):
        return recheck["result"]
    return None


def classify(code, out):
    """把领取结果归类为 CLAIMED / ALREADY / DEFERRED / FAILED。

    有回查结果时以回查为准：领取请求返回 429「请求处理中」后，回查到"今日已签"才算 ALREADY，
    回查仍未签则是 DEFERRED（本轮未确认），回查本身失败按 FAILED——绝不能因为领取请求
    本身没有报错就算签到完成。
    """
    if not isinstance(out, dict):
        return "FAILED"
    recheck = _recheck_dict(out)
    if recheck is not None:
        state = recheck.get("result")
        if state in ("ALREADY", "DEFERRED"):
            return state
        return "FAILED"
    if code != 0:
        return "FAILED"
    body = out.get("body")
    http = out.get("http", 200)
    if body is None or signin._is_already_checked_in(http, body):
        return "ALREADY"
    return "CLAIMED"


def retryable(code, out):
    """只有"可能自己会好"的失败才重试：认证/权限/凭据类问题重试多少次都一样。"""
    if code == 0:
        return False
    if not isinstance(out, dict):
        return True
    if _result_of(out) in NON_RETRYABLE_RESULTS or _http_of(out) in (401, 403):
        return False
    return True


def credential_rejected(out):
    """这份凭据被服务端拒绝或文件损坏（而不是网络/服务端抖动）——只有这种情形值得换同一版本的较早副本。"""
    if not isinstance(out, dict):
        return False
    return _result_of(out) in CREDENTIAL_REJECTED_RESULTS


def describe(state, out):
    """一句人话汇报。"""
    body = out.get("body") if isinstance(out, dict) else None
    if state == "CLAIMED":
        credit = signin.dig(body, "credit")
        if credit is None:
            credit = signin.dig(body, "today_credit")
        suffix = "（+%s）" % signin.fmt_credit(credit) if credit is not None else ""
        return "签到完成" + suffix
    if state == "ALREADY":
        recheck = _recheck_dict(out)
        if recheck is not None and recheck.get("report"):
            return str(recheck["report"])
        text = out.get("report") if isinstance(out, dict) else None
        return str(text) if text else "今日已领取"
    if state == "DEFERRED":
        return "服务端处理中，本轮未确认"
    # FAILED：优先用脚本给出的 report；否则把伪 HTTP 码（-1 网络 / -2 预算）翻译成人话
    text = out.get("report") if isinstance(out, dict) else None
    if text:
        return str(text)
    http = _http_of(out)
    return "领取失败%s" % ("（%s）" % signin._http_label(http) if http else "")


def _safe_mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _claim(path):
    """领取一次，返回 (code, out)。异常不外抛。"""
    try:
        code, out, _quiet, _steps = signin._run_one_account("claim", path)
        return code, out
    except Exception as exc:
        return 2, {"result": "ERROR", "report": "领取异常（%s）" % type(exc).__name__}


def edition_of(path, data):
    """这份凭据属于哪个版本的客户端：cn 国内版 / ai 国际版（WorkBuddy AI）。

    与 signin.py 选接口的判定一致——看凭据里的域名或端点；文件读不出来时退回文件名
    （workbuddy-desktop-ai.info 是国际版）。其它一律按国内版处理。
    """
    if isinstance(data, dict):
        try:
            edition = signin._session_edition(data)
        except Exception:
            edition = None
        if edition in EDITION_LABELS:
            return edition
    ai_name = os.path.basename(getattr(signin, "AI_AUTH_BASENAME", "workbuddy-desktop-ai.info"))
    return "ai" if os.path.basename(path).casefold() == ai_name.casefold() else "cn"


def current_logins():
    """磁盘上可用的登录凭据，每份一条：{path, uid, mtime, edition}，最近写入的在前。

    读不出 JSON 的文件也保留在列表里：由领取阶段按"凭据损坏"汇报，而不是在这里悄悄吞掉。
    """
    found = []
    for path in signin.find_auth_files():
        data = None
        uid = None
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            uid = str((data.get("account") or {}).get("uid") or "") or None
        except Exception:
            data = None
        found.append({"path": path, "uid": uid, "mtime": _safe_mtime(path),
                      "edition": edition_of(path, data)})
    return found


def login_groups(logins):
    """把凭据按客户端版本分组：一组 = 一个版本的"当前登录"，组内最近写入的在前。

    国内版与国际版客户端各有一份当前登录，所以每个版本各领一次，互不影响。同一版本出现
    多份文件（新旧版本客户端把凭据写在 different 位置）只是同一登录的新旧副本：只认最近
    写入的那份，它被服务端拒绝时才换较早的副本。组的顺序固定为 国内版 → 国际版。
    """
    groups = {}
    for login in logins:
        groups.setdefault(login["edition"], []).append(login)
    return [groups[key] for key in sorted(
        groups, key=lambda key: EDITION_ORDER.index(key) if key in EDITION_ORDER else len(EDITION_ORDER))]


def _credits_of(state, out):
    if state != "CLAIMED" or not isinstance(out, dict):
        return None
    credit = signin.dig(out.get("body"), "credit")
    return credit if credit is not None else signin.dig(out.get("body"), "today_credit")


def account_summary(login, state, code, out):
    """写进日志 accounts 列表的那一项：一个账号一条。"""
    return {"edition": login["edition"], "uid": signin._uid_hint(login["uid"]) or None,
            "auth_file": os.path.basename(login["path"]), "state": state, "code": code,
            "credits_gained": _credits_of(state, out), "report": describe(state, out)}


def run_claim(path, deadline):
    """单个账号领取 + 限次重试（只有网络 / 5xx 这类可能自己会好的失败才重试）。

    deadline 是整个脚本的时间上限（time.monotonic 秒）：超过就不再安排下一轮等待。
    """
    rounds = 0
    while True:
        code, out = _claim(path)
        state = classify(code, out)
        if state in TERMINAL_STATES:
            return state, code, out
        rounds += 1
        if not retryable(code, out) or rounds >= MAX_ROUNDS:
            return state, code, out
        wait = RETRY_WAIT_SECONDS[min(rounds - 1, len(RETRY_WAIT_SECONDS) - 1)]
        if time.monotonic() + wait > deadline:
            return state, code, out
        time.sleep(wait)


def claim_group(group, deadline):
    """领取一个版本客户端的当前登录，返回内部记录：

    state / code / out  最终结果；login  产生该结果的凭据；group  该版本的全部凭据；
    rejected  被放弃的较早副本；renewable  最近写入的那份因 401 被拒时记下它的路径
    （客户端续期会重写它，等一会儿值得），否则 None。
    """
    primary = group[0]
    state, code, out = run_claim(primary["path"], deadline)
    primary_http = _http_of(out)
    used, rejected = primary, []
    for fallback in group[1:]:
        if state in TERMINAL_STATES or not credential_rejected(out):
            break
        # 最近写入的这份被服务端拒绝或已损坏：换同一版本的较早副本再试
        rejected.append({"uid": signin._uid_hint(used["uid"]) or None,
                         "auth_file": os.path.basename(used["path"]),
                         "state": state, "report": describe(state, out)})
        used = fallback
        state, code, out = run_claim(fallback["path"], deadline)
    return {"group": group, "login": used, "state": state, "code": code, "out": out,
            "rejected": rejected, "renewable": primary["path"] if primary_http == 401 else None}


def wait_for_refresh(watchers, deadline):
    """等客户端重写其中任一份被拒的凭据（文件 mtime 变化）或到期。

    watchers: [(记录下标, 凭据路径, 最初看到的 mtime)]。返回刚刚发生变化的那几项。
    """
    while True:
        changed = [item for item in watchers if _safe_mtime(item[1]) != item[2]]
        if changed or time.monotonic() >= deadline:
            return changed
        time.sleep(LIVE_POLL_SECONDS)


def claim_all(logins, deadline):
    """每个版本的当前登录各领一次。被拒（401，多半是它的客户端还没启动续期）的账号
    等客户端续期后补试一次，其它账号不受影响。返回内部记录列表（一个版本一条）。"""
    records = [claim_group(group, deadline) for group in login_groups(logins)]
    watchers = [(index, record["renewable"], record["group"][0]["mtime"])
                for index, record in enumerate(records)
                if record["renewable"] and record["state"] not in TERMINAL_STATES]
    if watchers and LIVE_WAIT_SECONDS > 0:
        deadline_live = min(deadline, time.monotonic() + LIVE_WAIT_SECONDS)
        while watchers and time.monotonic() < deadline_live:
            changed = wait_for_refresh(watchers, deadline_live)
            if not changed:
                break  # 等到期也没等到任何客户端续期
            for item in changed:
                watchers.remove(item)
                records[item[0]] = claim_group(records[item[0]]["group"], deadline)  # 续期后补试一次
    return records


def summarize(records, autostart):
    """把各账号记录合成一行日志：accounts 每账号一项，顶层字段是全部账号的汇总。"""
    accounts = []
    for record in records:
        entry = account_summary(record["login"], record["state"], record["code"], record["out"])
        if record["rejected"]:
            entry["fallbacks"] = record["rejected"]
        accounts.append(entry)
    done = all(entry["state"] in TERMINAL_STATES for entry in accounts)
    claimed = [entry for entry in accounts if entry["state"] == "CLAIMED"]
    if not done:
        state = "DEFERRED" if any(entry["state"] == "DEFERRED" for entry in accounts) else "FAILED"
    else:
        state = "CLAIMED" if claimed else "ALREADY"
    credits = [entry["credits_gained"] for entry in claimed if entry["credits_gained"] is not None]
    reports = [entry["report"] if len(accounts) == 1 else
               "%s %s：%s" % (edition_label(entry["edition"]),
                              entry["uid"] or entry["auth_file"], entry["report"])
               for entry in accounts]
    payload = {
        "result": "DONE" if done else "PARTIAL",
        "step": "boot-claim",
        "accounts": accounts,
        "state": state,
        "code": 0 if done else max([entry["code"] for entry in accounts] or [1]),
        "credits_gained": sum(credits) if credits else None,
        "autostart": autostart,
        "report": "；".join(reports),
        "needs_attention": not done,
    }
    for key in ("refresh_error", "error"):
        for record in records:
            if record["state"] not in TERMINAL_STATES and isinstance(record["out"], dict) \
                    and record["out"].get(key):
                payload[key] = record["out"][key]
                break
    return payload


def main():
    acquired, lock_handle = acquire_single_instance()
    if not acquired:
        signin.emit({"result": "SKIPPED", "needs_attention": False,
                     "report": "已有一个领取进程在跑，本次启动跳过"}, "silent-boot-claim")
        return 0

    try:
        autostart = "skipped"
        # 首次运行即注册开机自启；目录改名/移动后指向失效也会在这里自愈。
        autostart = ensure_autostart()
        logins = current_logins()
        waited = 0.0
        if not logins and LIVE_WAIT_SECONDS > 0:
            # 开机时客户端往往还没启动、更没登录：等一会儿，登录一出现就接着领。
            deadline = time.monotonic() + LIVE_WAIT_SECONDS
            while time.monotonic() < deadline:
                time.sleep(LIVE_POLL_SECONDS)
                waited = LIVE_WAIT_SECONDS - max(0.0, deadline - time.monotonic())
                logins = current_logins()
                if logins:
                    break
        if not logins:
            _path, looked = signin.find_auth_file()
            waited_text = "（已等待约 %d 秒）" % waited if waited >= 1 else ""
            signin.emit({"result": "NO_ACCOUNTS", "needs_attention": True, "looked_in": looked,
                         "autostart": autostart,
                         "report": "未找到 WorkBuddy 桌面端的登录凭据%s：请先在桌面端登录后"
                                   "再运行，或用 WORKBUDDY_AUTH_FILE 指定凭据文件" % waited_text},
                        "silent-boot-claim")
            return 1

        signin._start_budget()
        records = claim_all(logins, time.monotonic() + TOTAL_DEADLINE_SECONDS)
        payload = summarize(records, autostart)
        # 一律落 signin.log（"silent" 前缀即"必定写日志"）；另有控制台时再补一份到屏幕。
        signin.emit(payload, "silent-boot-claim")
        if sys.stdout is not None:
            try:
                print(signin._dumps(payload))
            except Exception:
                pass
        return 0 if payload["result"] == "DONE" else 1
    finally:
        if lock_handle is not None:
            try:
                lock_handle.close()
            except Exception:
                pass


if __name__ == "__main__":
    try:
        exit_code = main()
    except Exception as exc:  # 开机自启没有控制台，不写日志这次失败就无迹可寻
        payload = {"result": "ERROR", "step": "boot-claim", "needs_attention": True,
                   "report": "脚本运行异常（%s: %s）" % (type(exc).__name__, str(exc)[:300])}
        try:
            signin.emit(payload, "silent-boot-claim")
        except Exception:
            log_raw(payload)
        exit_code = 2
    sys.exit(exit_code)
