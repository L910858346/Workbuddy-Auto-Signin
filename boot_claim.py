#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""boot_claim.py — 开机自启的一次性签到领取（只领客户端当前登录的账号）

运行链路只有这一条：
  开机（登录）后自动运行一次
    → 读取 WorkBuddy 桌面端当前的登录凭据
      （开机时还没登录就先等一会儿，登录出现即接上，最多等 5 分钟）
    → 领取该账号的每日签到
    → 拿到「签到完成」或「今日已领取」
    → 进程自行退出（不留窗口、不常驻）

不包含：
  * 定时触发器：只由「启动」文件夹在开机登录时启动一次；
  * 多账号：一台机器同一时刻只有一份登录态，脚本只领当前登录的那个账号；
  * 成长中心：礼物、任务、盲盒、兑换、抽奖、补登，一个请求都不发；
  * 轮询：跑完就结束，没有下一轮。

用法：
  pythonw boot_claim.py      # 开机自启（无窗口，结果写 signin.log）
  python  boot_claim.py      # 手动验证（结果同时打到控制台）

日志：每次运行都会在 signin.log 追加一行 JSON，脚本自身崩溃时也会写入一条 ERROR。
退出码：0 = 签到完成或今日已领取；1 = 未完成；2 = 脚本异常。
"""

import json
import os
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


def classify(code, out):
    """把领取结果归类为 CLAIMED / ALREADY / DEFERRED / FAILED。"""
    if code != 0 or not isinstance(out, dict):
        return "FAILED"

    recheck = out.get("recheck")
    if isinstance(recheck, (tuple, list)) and len(recheck) > 1:
        body = recheck[1] if isinstance(recheck[1], dict) else {}
        state = body.get("result")
        if state == "ALREADY":
            return "ALREADY"
        if state == "DEFERRED":
            return "DEFERRED"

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
    if out.get("result") in ("AUTH_REJECTED", "AUTH_ERROR", "AUTH_REQUIRED", "NO_AUTH",
                             "NO_SESSION", "FORBIDDEN", "EXPIRED", "MISSING",
                             "UID_MISMATCH", "RUNTIME_NOT_FOUND"):
        return False
    http = out.get("http")
    if isinstance(http, int) and http in (401, 403):
        return False
    return True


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
        recheck = out.get("recheck") if isinstance(out, dict) else None
        if isinstance(recheck, (tuple, list)) and len(recheck) > 1 \
                and isinstance(recheck[1], dict) and recheck[1].get("report"):
            return str(recheck[1]["report"])
        return "今日已领取"
    if state == "DEFERRED":
        return "服务端处理中，本轮未确认"
    text = out.get("report") if isinstance(out, dict) else None
    if text:
        return str(text)
    http = out.get("http") if isinstance(out, dict) else None
    return "领取失败%s" % ("（HTTP %s）" % http if http else "")


def current_login():
    """客户端当前登录：(凭据文件路径, uid, 文件修改时间)。读不到时对应项为 None。"""
    try:
        path, _ = signin.find_auth_file()
        if not path:
            return None, None, None
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        uid = str((data.get("account") or {}).get("uid") or "")
        return path, uid or None, os.path.getmtime(path)
    except Exception:
        return None, None, None


def wait_for_login_refresh(path, before, seconds):
    """等客户端重写登录文件（即续期了令牌）。返回是否等到了。"""
    deadline = time.monotonic() + max(0, seconds)
    while True:
        try:
            if os.path.getmtime(path) != before:
                return True
        except OSError:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(LIVE_POLL_SECONDS)


def _claim(path):
    """领取一次，返回 (code, out)。异常不外抛。"""
    try:
        code, out, _quiet, _steps = signin._run_one_account("claim", path)
        return code, out
    except Exception as exc:
        return 2, {"result": "ERROR", "report": "领取异常（%s）" % type(exc).__name__}


def run_claim(path, mtime):
    """领取 + 限次重试。开机时签到常先于客户端启动，被拒就等客户端续期后再试一次。"""
    started = time.monotonic()
    rounds = 0
    waited = False
    while True:
        code, out = _claim(path)
        state = classify(code, out)
        if state in TERMINAL_STATES:
            return state, code, out
        elapsed = time.monotonic() - started
        rejected = isinstance(out, dict) and out.get("http") == 401
        if rejected and not waited and LIVE_WAIT_SECONDS > 0:
            waited = True
            left = TOTAL_DEADLINE_SECONDS - elapsed
            if left > LIVE_POLL_SECONDS and wait_for_login_refresh(
                    path, mtime, min(LIVE_WAIT_SECONDS, left)):
                continue  # 这次补试不占网络重试的轮次
        rounds += 1
        if not retryable(code, out) or rounds >= MAX_ROUNDS:
            return state, code, out
        wait = RETRY_WAIT_SECONDS[min(rounds - 1, len(RETRY_WAIT_SECONDS) - 1)]
        if time.monotonic() - started + wait > TOTAL_DEADLINE_SECONDS:
            return state, code, out
        time.sleep(wait)


def main():
    acquired, lock_handle = acquire_single_instance()
    if not acquired:
        signin.emit({"result": "SKIPPED", "needs_attention": False,
                     "report": "已有一个领取进程在跑，本次启动跳过"}, "silent-boot-claim")
        return 0

    try:
        path, uid, mtime = current_login()
        waited = 0.0
        if not path and LIVE_WAIT_SECONDS > 0:
            # 开机时客户端往往还没启动、更没登录：等一会儿，登录一出现就接着领。
            deadline = time.monotonic() + LIVE_WAIT_SECONDS
            while time.monotonic() < deadline:
                time.sleep(LIVE_POLL_SECONDS)
                waited = LIVE_WAIT_SECONDS - max(0.0, deadline - time.monotonic())
                path, uid, mtime = current_login()
                if path:
                    break
        if not path:
            waited_text = "（已等待约 %d 秒）" % waited if waited >= 1 else ""
            signin.emit({"result": "NO_ACCOUNTS", "needs_attention": True,
                         "report": "未找到 WorkBuddy 桌面端的登录凭据%s：请先在桌面端登录后"
                                   "再运行，或用 WORKBUDDY_AUTH_FILE 指定凭据文件" % waited_text},
                        "silent-boot-claim")
            return 1

        signin._start_budget()
        state, code, out = run_claim(path, mtime)
        done = state in TERMINAL_STATES
        body = out.get("body") if isinstance(out, dict) else None
        credits = signin.dig(body, "credit") if state == "CLAIMED" else None
        if state == "CLAIMED" and credits is None:
            credits = signin.dig(body, "today_credit")
        payload = {
            "result": "DONE" if done else "PARTIAL",
            "step": "boot-claim",
            "account": "current",
            "uid": signin._uid_hint(uid) if uid else None,
            "state": state,
            "code": code,
            "credits_gained": credits,
            "report": describe(state, out),
            "needs_attention": not done,
        }
        for key in ("refresh_error", "error"):
            if isinstance(out, dict) and out.get(key):
                payload[key] = out[key]
        # 一律落 signin.log（"silent" 前缀即"必定写日志"）；另有控制台时再补一份到屏幕。
        signin.emit(payload, "silent-boot-claim")
        if sys.stdout is not None:
            try:
                print(signin._dumps(payload))
            except Exception:
                pass
        return 0 if done else 1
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
