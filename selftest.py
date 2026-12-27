#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selftest.py — 离线自检：用假的网络层与解密助手跑遍 signin.py / boot_claim.py 的全部分支。

不联网、不读取桌面端的真实凭据：所有凭据都是临时目录里的明文测试令牌，
HTTP 返回按顺序喂给被测代码，重试等待被替换成空操作。

用法：
    python selftest.py              # 全部用例
    python selftest.py -k claim     # 只跑名字含 claim 的用例（其余 unittest 参数同样可用）

退出码：0 全部通过；1 有失败用例。
"""

import base64
import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import boot_claim  # noqa: E402
import signin  # noqa: E402

UID_A = "a0000000-0000-0000-0000-000000000001"
UID_B = "b0000000-0000-0000-0000-000000000002"
TOKEN_A = "tok_plain_aaaaaaaaaaaaaaaaaaaaaaaa"
TOKEN_B = "tok_plain_bbbbbbbbbbbbbbbbbbbbbbbb"
DECRYPTED = "tok_decrypted_ccccccccccccccccccccc"
STATUS_URL_SUFFIX = "/v2/billing/meter/checkin-activity-status"
CLAIM_URL_SUFFIX = "/v2/billing/meter/daily-checkin"
ALREADY_MSG = {"code": 10001, "msg": "今天已签到，请明天再来"}
IN_FLIGHT = (429, {"code": 10001, "msg": "请求处理中，请勿重复操作"})
AUTH_401 = (401, {"code": 401, "msg": "Unauthorized"})
AUTH_403 = (403, {"code": 403, "msg": "Forbidden"})


def session(uid=UID_A, token=TOKEN_A, domain=None, endpoint=None):
    auth = {"accessToken": token, "tokenType": "Bearer"}
    if domain:
        auth["domain"] = domain
    if endpoint:
        auth["endpoint"] = endpoint
    return {"auth": auth, "account": {"uid": uid, "nickname": "test"}}


def status_body(checked=False, credit=25, streak=1, total=25):
    return {"code": 0, "msg": "OK", "data": {
        "active": True, "today_checked_in": checked, "today_credit": credit,
        "daily_credit": credit, "streak_days": streak, "total_credits": total}}


def claimed_body(credit=100):
    return {"code": 0, "msg": "OK", "data": {"credit": credit}}


def encrypted_envelope():
    """结构合法（但密文是随机字节）的 sym-v1 信封，用来走通凭据格式校验。"""
    envelope = {
        "suite": 1,
        "keyId": "0123456789abcdef",
        "nonce": base64.b64encode(b"n" * 12).decode(),
        "authTag": base64.b64encode(b"t" * 16).decode(),
        "ciphertext": base64.b64encode(b"c" * 64).decode(),
    }
    return {"$wbEncrypted": 1,
            "envelope": base64.b64encode(json.dumps(envelope).encode()).decode()}


class FakeNet:
    """按调用顺序返回预设的 (code, body)；用完后重复最后一项。记录每一次请求。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def __call__(self, url, headers, method="GET", payload=None, timeout=30):
        self.calls.append({"url": url, "method": method, "headers": dict(headers),
                           "payload": payload})
        if len(self.script) > 1:
            return self.script.pop(0)
        return self.script[0]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wb-selftest-")
        self.log = os.path.join(self.tmp.name, "signin.log")
        self._saved_env = {}
        for key, value in (("WORKBUDDY_SIGNIN_LOG", self.log),
                           ("WORKBUDDY_AUTH_FILE", None),
                           ("WORKBUDDY_LIVE_WAIT_SECONDS", "0"),
                           ("WORKBUDDY_NO_AUTOSTART", "1"),
                           ("WORKBUDDY_BUDGET_SECONDS", None),
                           ("WORKBUDDY_EXE", None)):
            self._set_env(key, value)
        signin._sensitive_values.clear()
        signin._started_at = None
        signin._budget_seconds = signin.DEFAULT_BUDGET_SECONDS
        signin._config_warning = None
        self._sleep = mock.patch("time.sleep", lambda s: None)
        self._sleep.start()
        self.net = FakeNet([])
        self._request = mock.patch.object(signin, "_request", self.net)
        self._request.start()
        self._live_wait = boot_claim.LIVE_WAIT_SECONDS
        boot_claim.LIVE_WAIT_SECONDS = 0
        self._runtime = mock.patch.object(
            signin, "find_workbuddy_runtime", return_value=r"C:\Fake\WorkBuddy.exe")
        self._runtime.start()

    def tearDown(self):
        boot_claim.LIVE_WAIT_SECONDS = self._live_wait
        self._runtime.stop()
        self._request.stop()
        self._sleep.stop()
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def _set_env(self, key, value):
        self._saved_env[key] = os.environ.get(key)
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

    def script(self, *responses):
        self.net = FakeNet(list(responses))
        self._request.stop()
        self._request = mock.patch.object(signin, "_request", self.net)
        self._request.start()
        return self.net

    def write_session(self, name="auth.info", uid=UID_A, token=TOKEN_A, mtime=None, **auth):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(session(uid, token, **auth), handle)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def use_session(self, **kwargs):
        os.environ["WORKBUDDY_AUTH_FILE"] = self.write_session(**kwargs)

    def run_signin(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = signin.main(list(args))
        return code, [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]

    def run_boot(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = boot_claim.main()
        return code, self.last_log()

    def log_lines(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as handle:
            return [json.loads(re.sub(r"^\[[^\]]+\] ", "", line))
                    for line in handle.read().splitlines() if line.strip()]

    def last_log(self):
        lines = self.log_lines()
        return lines[-1] if lines else None

    def use_candidates(self, *paths):
        """替代自动探测：给 boot_claim / find_auth_file 一组固定的凭据路径。"""
        patcher = mock.patch.object(signin, "find_auth_files", lambda: list(paths), create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        # 旧版本没有 find_auth_files 时退回 find_auth_file（兼容未修改的脚本）
        if not hasattr(signin, "find_auth_files"):
            patcher.stop()
            return False
        return True


# ---------------------------------------------------------------- 命令行

class ArgTests(Base):
    def test_help_exit0_and_no_log(self):
        code, lines = self.run_signin()
        self.assertEqual(code, 0)
        self.assertEqual(lines[-1]["result"], "HELP")
        self.assertEqual(self.log_lines(), [])

    def test_dash_h_is_help(self):
        code, lines = self.run_signin("-h")
        self.assertEqual(code, 0)
        self.assertEqual(lines[-1]["result"], "HELP")

    def test_removed_actions_make_no_request(self):
        for action in ("auto", "silent", "growth", "silent-poll", "silent-growth"):
            self.net = FakeNet([])
            with mock.patch.object(signin, "_request", self.net):
                code, lines = self.run_signin(action)
            self.assertEqual(code, 2, action)
            self.assertEqual(lines[-1]["result"], "REMOVED", action)
            self.assertEqual(self.net.calls, [], action)

    def test_removed_account_actions(self):
        for action in ("bind", "accounts", "use", "unbind"):
            code, lines = self.run_signin(action)
            self.assertEqual(code, 2, action)
            self.assertEqual(lines[-1]["result"], "REMOVED", action)
            self.assertIn("已移除", lines[-1]["report"])

    def test_unknown_action(self):
        code, lines = self.run_signin("bogus")
        self.assertEqual(code, 2)
        self.assertEqual(lines[-1]["result"], "ERROR")
        self.assertIn("未知命令", lines[-1]["report"])
        self.assertEqual(lines[-1]["command"], "bogus")

    def test_account_flag_rejected(self):
        code, lines = self.run_signin("claim", "--account", "current")
        self.assertEqual(code, 2)
        self.assertIn("--account 已移除", lines[-1]["report"])

    def test_too_many_args(self):
        code, lines = self.run_signin("claim", "extra")
        self.assertEqual(code, 2)
        self.assertIn("参数过多", lines[-1]["report"])

    def test_unknown_flag(self):
        code, lines = self.run_signin("status", "--force")
        self.assertEqual(code, 2)
        self.assertIn("已移除", lines[-1]["report"])


# ---------------------------------------------------------------- 离线路径

class OfflineTests(Base):
    def test_no_accounts(self):
        os.environ["WORKBUDDY_AUTH_FILE"] = os.path.join(self.tmp.name, "missing.info")
        code, lines = self.run_signin("status")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["result"], "NO_ACCOUNTS")
        self.assertIn("WORKBUDDY_AUTH_FILE", lines[-1]["report"])
        self.assertEqual(self.net.calls, [])

    def test_doctor_plaintext_needs_no_runtime_or_network(self):
        self.use_session()
        code, lines = self.run_signin("doctor")
        self.assertEqual(code, 0)
        self.assertEqual(lines[-1]["result"], "AUTH_READY")
        self.assertEqual(lines[-1]["credential_format"], "plaintext")
        self.assertFalse(lines[-1]["online_checked"])
        self.assertEqual(self.net.calls, [])

    def test_doctor_encrypted_probes_runtime(self):
        self.use_session(token=encrypted_envelope())
        with mock.patch.object(signin, "_run_auth_helper",
                               return_value={"version": 1, "ok": True, "electron": "37.10.3"}) as helper:
            code, lines = self.run_signin("doctor")
        self.assertEqual(code, 0)
        self.assertEqual(lines[-1]["result"], "AUTH_READY")
        self.assertEqual(lines[-1]["credential_format"], "sym-v1")
        self.assertEqual(lines[-1]["electron_version"], "37.10.3")
        self.assertEqual(lines[-1]["runtime"], r"C:\Fake\WorkBuddy.exe")
        self.assertEqual(helper.call_args[0][1], {"operation": "probe"})

    def test_doctor_encrypted_without_runtime(self):
        self.use_session(token=encrypted_envelope())
        with mock.patch.object(signin, "find_workbuddy_runtime",
                               side_effect=signin.AuthError("RUNTIME_NOT_FOUND")):
            code, lines = self.run_signin("doctor")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["result"], "AUTH_ERROR")
        self.assertEqual(lines[-1]["reason"], "RUNTIME_NOT_FOUND")

    def test_corrupt_credential_file(self):
        path = os.path.join(self.tmp.name, "bad.info")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        os.environ["WORKBUDDY_AUTH_FILE"] = path
        code, lines = self.run_signin("status")
        self.assertEqual(code, 2)
        self.assertEqual(lines[-1]["result"], "ERROR")
        self.assertEqual(self.net.calls, [])

    def test_credential_missing_uid(self):
        path = os.path.join(self.tmp.name, "nouid.info")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"auth": {"accessToken": TOKEN_A}, "account": {}}, handle)
        os.environ["WORKBUDDY_AUTH_FILE"] = path
        code, lines = self.run_signin("status")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["result"], "NO_SESSION")
        self.assertEqual(self.net.calls, [])

    def test_invalid_endpoint_rejected_offline(self):
        self.use_session(endpoint="http://plain.example")
        code, lines = self.run_signin("status")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["reason"], "INVALID_FORMAT")
        self.assertEqual(self.net.calls, [])


# ---------------------------------------------------------------- 在线路径（假网络）

class OnlineTests(Base):
    def test_status_ok(self):
        self.use_session()
        self.script((200, status_body()))
        code, lines = self.run_signin("status")
        self.assertEqual(code, 0)
        self.assertEqual(self.net.calls[0]["url"], "https://copilot.tencent.com" + STATUS_URL_SUFFIX)
        self.assertEqual(self.net.calls[0]["headers"]["Authorization"], "Bearer " + TOKEN_A)
        self.assertEqual(self.net.calls[0]["headers"]["X-User-Id"], UID_A)
        self.assertEqual(self.net.calls[0]["method"], "POST")
        self.assertEqual(lines[-1]["result"], "OK")
        self.assertEqual(len(self.log_lines()), 1, "一条命令只写一行日志")

    def test_ai_edition_uses_ai_endpoint_and_domain_header(self):
        self.use_session(domain="www.workbuddy.ai")
        self.script((200, status_body()))
        code, lines = self.run_signin("status")
        self.assertEqual(code, 0)
        self.assertEqual(self.net.calls[0]["url"], "https://www.workbuddy.ai" + STATUS_URL_SUFFIX)
        self.assertEqual(self.net.calls[0]["headers"]["X-Domain"], "www.workbuddy.ai")

    def test_explicit_endpoint_wins(self):
        self.use_session(domain="www.workbuddy.ai", endpoint="https://custom.example/api/")
        self.script((200, status_body()))
        self.run_signin("status")
        self.assertEqual(self.net.calls[0]["url"], "https://custom.example/api" + STATUS_URL_SUFFIX)

    def test_enterprise_headers(self):
        path = os.path.join(self.tmp.name, "ent.info")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"auth": {"accessToken": TOKEN_A}, "account": {"uid": UID_A, "enterpriseId": "ent-1"}},
                      handle)
        os.environ["WORKBUDDY_AUTH_FILE"] = path
        self.script((200, status_body()))
        self.run_signin("status")
        self.assertEqual(self.net.calls[0]["headers"]["X-Enterprise-Id"], "ent-1")
        self.assertEqual(self.net.calls[0]["headers"]["X-Tenant-Id"], "ent-1")

    def test_status_401_not_retried(self):
        self.use_session()
        self.script(AUTH_401)
        code, lines = self.run_signin("status")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["result"], "AUTH_REJECTED")
        self.assertEqual(lines[-1]["http"], 401)
        self.assertEqual(len(self.net.calls), 1)

    def test_status_403(self):
        self.use_session()
        self.script(AUTH_403)
        code, lines = self.run_signin("status")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["result"], "FORBIDDEN")
        self.assertIn("403", lines[-1]["report"])

    def test_status_network_failure_reports_network(self):
        self.use_session()
        self.script((-1, {"error": "getaddrinfo failed"}))
        code, lines = self.run_signin("status")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["result"], "NETWORK")
        self.assertIn("网络不可达", lines[-1]["report"])
        self.assertGreater(len(self.net.calls), 1, "网络失败应按退避节奏重试")

    def test_network_recovers_then_ok(self):
        self.use_session()
        self.script((-1, {"error": "x"}), (200, status_body()))
        code, lines = self.run_signin("status")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.net.calls), 2)

    def test_server_5xx_recovers(self):
        self.use_session()
        self.script((502, {"error": "bad gateway"}), (200, status_body()))
        code, lines = self.run_signin("status")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.net.calls), 2)

    def test_all_runs_status_then_claim(self):
        self.use_session()
        self.script((200, status_body(checked=False)), (200, claimed_body(100)))
        code, lines = self.run_signin("all")
        self.assertEqual(code, 0)
        self.assertEqual([c["url"].rsplit("/", 1)[-1] for c in self.net.calls],
                         ["checkin-activity-status", "daily-checkin"])
        self.assertEqual(len(self.log_lines()), 2, "all 写两行：status 与 claim 各一行，不重复")

    def test_claim_success(self):
        self.use_session()
        self.script((200, claimed_body(100)))
        code, lines = self.run_signin("claim")
        self.assertEqual(code, 0)
        self.assertEqual(lines[-1]["result"], "CLAIMED")
        self.assertFalse(lines[-1]["needs_attention"])

    def test_claim_already_null_body(self):
        self.use_session()
        self.script((200, None))
        code, lines = self.run_signin("claim")
        self.assertEqual(code, 0)
        self.assertEqual(lines[-1]["result"], "ALREADY")

    def test_claim_already_400_message(self):
        self.use_session()
        self.script((400, ALREADY_MSG))
        code, lines = self.run_signin("claim")
        self.assertEqual(code, 0)
        self.assertEqual(lines[-1]["result"], "ALREADY")

    def test_claim_in_flight_then_recheck_already(self):
        self.use_session()
        self.script(IN_FLIGHT, (200, status_body(checked=True)))
        code, lines = self.run_signin("claim")
        self.assertEqual(code, 0)
        self.assertEqual(lines[-1]["result"], "ALREADY")
        self.assertEqual(lines[-1]["recheck"]["result"], "ALREADY")
        self.assertEqual(len(self.net.calls), 2)

    def test_claim_in_flight_then_recheck_deferred_is_not_success(self):
        self.use_session()
        self.script(IN_FLIGHT, (200, status_body(checked=False)))
        code, lines = self.run_signin("claim")
        self.assertEqual(code, 1, "DEFERRED 表示本轮未确认，不能按成功退出")
        self.assertEqual(lines[-1]["result"], "DEFERRED")
        self.assertTrue(lines[-1]["needs_attention"])

    def test_claim_in_flight_recheck_network_error(self):
        self.use_session()
        self.script(IN_FLIGHT, (-1, {"error": "x"}))
        code, lines = self.run_signin("claim")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["recheck"]["result"], "NETWORK")

    def test_claim_in_flight_recheck_401(self):
        self.use_session()
        self.script(IN_FLIGHT, AUTH_401)
        code, lines = self.run_signin("claim")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["recheck"]["result"], "AUTH_REJECTED")

    def test_claim_403_not_retried(self):
        self.use_session()
        self.script(AUTH_403)
        code, lines = self.run_signin("claim")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["result"], "FORBIDDEN")
        self.assertEqual(len(self.net.calls), 1)

    def test_claim_business_error(self):
        self.use_session()
        self.script((400, {"code": 500, "msg": "活动未开始"}))
        code, lines = self.run_signin("claim")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["result"], "ERROR")
        self.assertEqual(lines[-1]["body"]["msg"], "活动未开始")
        self.assertIn("活动未开始", lines[-1]["report"])

    def test_claim_network_failure_reports_network(self):
        self.use_session()
        self.script((-1, {"error": "timed out"}))
        code, lines = self.run_signin("claim")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["result"], "NETWORK")
        self.assertNotIn("HTTP -1", json.dumps(lines, ensure_ascii=False))

    def test_budget_exhausted_reports_timeout_without_request(self):
        self.use_session()
        os.environ["WORKBUDDY_BUDGET_SECONDS"] = "0.001"
        self.script((200, status_body()))
        code, lines = self.run_signin("status")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["result"], "TIMEOUT")
        self.assertEqual(self.net.calls, [])


class BudgetTests(Base):
    def test_invalid_value_falls_back_with_warning(self):
        value, warning = signin._parse_budget()
        self.assertEqual((value, warning), (signin.DEFAULT_BUDGET_SECONDS, None))
        os.environ["WORKBUDDY_BUDGET_SECONDS"] = "abc"
        value, warning = signin._parse_budget()
        self.assertEqual(value, signin.DEFAULT_BUDGET_SECONDS)
        self.assertIn("不是数字", warning)

    def test_zero_and_negative_fall_back(self):
        for raw in ("0", "-5"):
            os.environ["WORKBUDDY_BUDGET_SECONDS"] = raw
            value, warning = signin._parse_budget()
            self.assertEqual(value, signin.DEFAULT_BUDGET_SECONDS)
            self.assertIn("必须为正数", warning)

    def test_over_maximum_clamped(self):
        os.environ["WORKBUDDY_BUDGET_SECONDS"] = "9999"
        value, warning = signin._parse_budget()
        self.assertEqual(value, signin.MAX_BUDGET_SECONDS)
        self.assertIn("超过上限", warning)

    def test_valid_value(self):
        os.environ["WORKBUDDY_BUDGET_SECONDS"] = "120"
        value, warning = signin._parse_budget()
        self.assertEqual((value, warning), (120.0, None))

    def test_warning_reaches_output(self):
        self.use_session()
        os.environ["WORKBUDDY_BUDGET_SECONDS"] = "abc"
        self.script((200, status_body()))
        code, lines = self.run_signin("status")
        self.assertEqual(code, 0)
        self.assertIn("config_warning", lines[-1])
        self.assertEqual(lines[-1]["config_warning"], signin._config_warning)


# ---------------------------------------------------------------- 加密凭据与助手

class EncryptedTests(Base):
    def test_decrypt_result_is_used_and_never_logged(self):
        self.use_session(token=encrypted_envelope())
        self.script((200, claimed_body(25)))
        helper = mock.patch.object(signin, "_run_auth_helper",
                                   return_value={"version": 1, "ok": True, "accessToken": DECRYPTED})
        with helper as helper_mock:
            code, lines = self.run_signin("claim")
        self.assertEqual(code, 0)
        self.assertEqual(helper_mock.call_args[0][1]["operation"], "decrypt")
        self.assertEqual(self.net.calls[0]["headers"]["Authorization"], "Bearer " + DECRYPTED)
        with open(self.log, encoding="utf-8") as handle:
            dumped = json.dumps(lines, ensure_ascii=False) + handle.read()
        self.assertNotIn(DECRYPTED, dumped)
        self.assertNotIn(TOKEN_A, dumped)
        self.assertIn(DECRYPTED, signin._sensitive_values)

    def test_helper_key_mismatch(self):
        self.use_session(token=encrypted_envelope())
        with mock.patch.object(signin, "_run_auth_helper",
                               side_effect=signin.AuthError("KEY_MISMATCH")):
            code, lines = self.run_signin("claim")
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["result"], "AUTH_ERROR")
        self.assertEqual(lines[-1]["reason"], "KEY_MISMATCH")
        self.assertEqual(self.net.calls, [])

    def test_token_format_rejects_bad_envelope(self):
        bad = encrypted_envelope()
        bad["envelope"] = bad["envelope"][:-8] + "AAAAAAAA"
        with self.assertRaises(signin.AuthError) as ctx:
            signin._token_format(bad)
        self.assertEqual(ctx.exception.reason, "INVALID_FORMAT")
        with self.assertRaises(signin.AuthError) as ctx:
            signin._token_format({"$wbEncrypted": 2, "envelope": "eA=="})
        self.assertEqual(ctx.exception.reason, "UNSUPPORTED_ENVELOPE")

    def test_parse_helper_reply_tolerates_prefix_noise(self):
        raw = b'[log] boot\n{"version":1,"ok":true,"electron":"37.0.0"}\n'
        self.assertEqual(signin._parse_helper_reply(raw)["electron"], "37.0.0")

    def test_parse_helper_reply_rejects_garbage(self):
        for raw in (b"", b"not json", b'{"ok":true}', b"\xff\xfe"):
            with self.assertRaises(signin.AuthError) as ctx:
                signin._parse_helper_reply(raw)
            self.assertEqual(ctx.exception.reason, "HELPER_PROTOCOL")

    def test_helper_timeout_bounded_by_budget(self):
        self.use_session(token=encrypted_envelope())
        signin._started_at = 0  # 预算已耗尽
        signin._budget_seconds = 1
        with self.assertRaises(signin.AuthError) as ctx:
            signin._run_auth_helper(r"C:\Fake\WorkBuddy.exe", {"operation": "probe"})
        self.assertEqual(ctx.exception.reason, "HELPER_TIMEOUT")


# ---------------------------------------------------------------- 纯函数

class UnitTests(Base):
    def test_is_already_checked_in(self):
        self.assertTrue(signin._is_already_checked_in(200, None))
        self.assertTrue(signin._is_already_checked_in(400, ALREADY_MSG))
        self.assertTrue(signin._is_already_checked_in(400, {"msg": "您今天已经签到过了"}))
        self.assertFalse(signin._is_already_checked_in(400, {"msg": "活动未开始"}))
        self.assertFalse(signin._is_already_checked_in(200, claimed_body()))
        self.assertFalse(signin._is_already_checked_in(401, ALREADY_MSG))

    def test_is_claim_in_flight(self):
        self.assertTrue(signin._is_claim_in_flight(*IN_FLIGHT))
        self.assertTrue(signin._is_claim_in_flight(429, {"code": 10001, "msg": "请求处理中"}))
        self.assertFalse(signin._is_claim_in_flight(429, {"code": 10001, "msg": "操作过于频繁"}))
        self.assertFalse(signin._is_claim_in_flight(429, {"code": 10002, "msg": IN_FLIGHT[1]["msg"]}))
        self.assertFalse(signin._is_claim_in_flight(200, IN_FLIGHT[1]))

    def test_edition_and_endpoint(self):
        self.assertEqual(signin._session_edition(session()), signin.EDITION_CN)
        self.assertEqual(signin._session_edition(session(domain="www.workbuddy.ai")), signin.EDITION_AI)
        self.assertEqual(signin._session_edition(session(endpoint="https://www.workbuddy.ai")), signin.EDITION_AI)
        self.assertEqual(signin.session_endpoint(session()), "https://copilot.tencent.com")
        self.assertEqual(signin.session_endpoint(session(domain="www.workbuddy.ai")), "https://www.workbuddy.ai")
        self.assertEqual(signin.session_endpoint(session(endpoint="https://x.example/")), "https://x.example")

    def test_registry_runtime_path(self):
        good = signin._registry_runtime_path(r'"D:\Apps\WorkBuddy\WorkBuddy.exe"', icon=True)
        self.assertEqual(good, r"D:\Apps\WorkBuddy\WorkBuddy.exe")
        good = signin._registry_runtime_path(r"D:\Apps\WorkBuddy\WorkBuddy.exe,0", icon=True)
        self.assertEqual(good, r"D:\Apps\WorkBuddy\WorkBuddy.exe")
        good = signin._registry_runtime_path(r"D:\Apps\WorkBuddy")
        self.assertEqual(good, r"D:\Apps\WorkBuddy\WorkBuddy.exe")
        self.assertIsNone(signin._registry_runtime_path(r'"D:\Apps\WorkBuddy\WorkBuddy.exe" /S', icon=True))
        self.assertIsNone(signin._registry_runtime_path(r"D:\Apps\Other\app.exe", icon=True))
        self.assertIsNone(signin._registry_runtime_path("relative\\WorkBuddy.exe"))
        self.assertIsNone(signin._registry_runtime_path(None))

    def test_parse_semver(self):
        self.assertEqual(signin._parse_semver("5.13.2"), (5, 13, 2))
        self.assertIsNone(signin._parse_semver("5.13.2.stub"))
        self.assertIsNone(signin._parse_semver(".5.13.2.stub"))
        self.assertIsNone(signin._parse_semver("1"))

    def test_dig(self):
        self.assertEqual(signin.dig({"data": {"credit": 3}}, "credit"), 3)
        self.assertIsNone(signin.dig({"data": {"credit": None}}, "credit"))
        self.assertIsNone(signin.dig("text", "credit"))

    def test_redact(self):
        signin._sensitive_values.add("secret-token-value")
        self.assertEqual(signin._redact("Authorization: secret-token-value end"), "Authorization: [REDACTED] end")
        signin._sensitive_values.add('quote"inside')
        self.assertEqual(signin._redact('a quote"inside b'), "a [REDACTED] b")
        self.assertEqual(signin._redact(json.dumps({"t": 'quote"inside'})), '{"t": "[REDACTED]"}')

    def test_dumps_never_raises(self):
        self.assertEqual(signin._dumps({"a": 1}), '{"a": 1}')
        class Weird:
            def __str__(self):
                raise RuntimeError("boom")

            __repr__ = __str__
        self.assertTrue(isinstance(signin._dumps({"w": Weird()}), str))

    def test_emit_falls_back_to_default_log_when_custom_path_unwritable(self):
        default_log = os.path.join(self.tmp.name, "signin.log")
        os.environ["WORKBUDDY_SIGNIN_LOG"] = self.tmp.name  # 目录不可写
        with mock.patch.object(signin, "__file__", os.path.join(self.tmp.name, "signin.py")):
            with mock.patch("builtins.open", side_effect=mock_open_factory(default_log)):
                signin.emit({"result": "OK"}, "status")
        self.assertTrue(os.path.exists(default_log))

    def test_emit_print_failure_does_not_break_logging(self):
        with mock.patch("builtins.print", side_effect=OSError("closed")):
            signin.emit({"result": "OK"}, "status")
        self.assertEqual(self.last_log()["result"], "OK")

    def test_single_instance_lock(self):
        ok1, handle1 = boot_claim.acquire_single_instance()
        ok2, handle2 = boot_claim.acquire_single_instance()
        self.assertTrue(ok1)
        self.assertFalse(ok2, "已有实例持锁时第二次必须被拒")
        handle1.close()
        ok3, handle3 = boot_claim.acquire_single_instance()
        self.assertTrue(ok3, "锁随句柄关闭自动释放")
        handle3.close()


def mock_open_factory(default_log):
    real_open = open

    def fake_open(file, mode="r", *args, **kwargs):
        if os.path.abspath(file) == os.path.abspath(default_log):
            return real_open(file, mode, *args, **kwargs)
        raise OSError("unwritable")

    return fake_open


# ---------------------------------------------------------------- boot_claim

class BootClaimTests(Base):
    def test_claimed(self):
        self.use_session()
        self.script((200, claimed_body(100)))
        code, last = self.run_boot()
        self.assertEqual(code, 0)
        self.assertEqual(last["result"], "DONE")
        self.assertEqual(last["state"], "CLAIMED")
        self.assertEqual(last["credits_gained"], 100)
        self.assertEqual(last["report"], "签到完成（+100）")
        self.assertEqual(last["accounts"][0]["uid"], UID_A[:8] + "…")
        self.assertFalse(last["needs_attention"])
        self.assertNotIn("uid", last, "账号标识只在 accounts 里按账号给出")

    def test_already_null_body(self):
        self.use_session()
        self.script((200, None))
        code, last = self.run_boot()
        self.assertEqual(code, 0)
        self.assertEqual((last["result"], last["state"]), ("DONE", "ALREADY"))
        self.assertEqual(last["report"], "今日已领取")
        self.assertIsNone(last["credits_gained"])

    def test_already_400_message(self):
        self.use_session()
        self.script((400, ALREADY_MSG))
        code, last = self.run_boot()
        self.assertEqual(code, 0)
        self.assertEqual(last["state"], "ALREADY")

    def test_in_flight_recheck_already_is_already_not_claimed(self):
        self.use_session()
        self.script(IN_FLIGHT, (200, status_body(checked=True, streak=2)))
        code, last = self.run_boot()
        self.assertEqual(code, 0)
        self.assertEqual(last["state"], "ALREADY", "回查已签不能报成签到完成")
        self.assertIn("今日已签过", last["report"])

    def test_in_flight_recheck_deferred_is_partial(self):
        self.use_session()
        self.script(IN_FLIGHT, (200, status_body(checked=False)))
        code, last = self.run_boot()
        self.assertEqual(code, 1, "服务端仍在处理不能按成功退出")
        self.assertEqual(last["result"], "PARTIAL")
        self.assertEqual(last["state"], "DEFERRED")
        self.assertEqual(last["report"], "服务端处理中，本轮未确认")
        self.assertEqual(len(self.net.calls), 2, "DEFERRED 不重复提交领取")

    def test_401_is_final_without_retry(self):
        self.use_session()
        self.script(AUTH_401)
        code, last = self.run_boot()
        self.assertEqual(code, 1)
        self.assertEqual((last["result"], last["state"]), ("PARTIAL", "FAILED"))
        self.assertIn("401", last["report"])
        self.assertEqual(len(self.net.calls), 1)

    def test_403_is_final_without_retry(self):
        self.use_session()
        self.script(AUTH_403)
        code, last = self.run_boot()
        self.assertEqual(code, 1)
        self.assertEqual(last["state"], "FAILED")
        self.assertEqual(len(self.net.calls), 1)

    def test_network_recovers_within_three_rounds(self):
        self.use_session()
        self.script((-1, {"error": "x"}), (-1, {"error": "x"}), (200, claimed_body(25)))
        code, last = self.run_boot()
        self.assertEqual(code, 0)
        self.assertEqual((last["state"], last["credits_gained"]), ("CLAIMED", 25))
        self.assertEqual(len(self.net.calls), 3)

    def test_network_exhausts_rounds_then_partial(self):
        self.use_session()
        self.script((-1, {"error": "x"}))
        code, last = self.run_boot()
        self.assertEqual(code, 1)
        self.assertEqual(last["state"], "FAILED")
        self.assertGreaterEqual(len(self.net.calls), 3)
        self.assertIn("网络不可达", last["report"])

    def test_live_wait_then_refresh_claims(self):
        boot_claim.LIVE_WAIT_SECONDS = 60
        self.use_session()
        self.script(AUTH_401, (200, claimed_body(100)))
        with mock.patch.object(boot_claim, "wait_for_refresh",
                               side_effect=lambda watchers, deadline: list(watchers)) as wait:
            code, last = self.run_boot()
        self.assertEqual(code, 0)
        self.assertEqual(last["state"], "CLAIMED")
        self.assertEqual(wait.call_count, 1)
        self.assertEqual(len(self.net.calls), 2)

    def test_live_wait_timeout_keeps_failure(self):
        boot_claim.LIVE_WAIT_SECONDS = 60
        self.use_session()
        self.script(AUTH_401)
        with mock.patch.object(boot_claim, "wait_for_refresh", return_value=[]):
            code, last = self.run_boot()
        self.assertEqual(code, 1)
        self.assertEqual(last["state"], "FAILED")
        self.assertEqual(len(self.net.calls), 1, "续期没等到就不能再补试")

    def test_live_wait_retries_only_the_refreshed_account(self):
        boot_claim.LIVE_WAIT_SECONDS = 60
        cn = self.write_session("workbuddy-desktop.info", uid=UID_A, token=TOKEN_A, mtime=2_000_000_000)
        ai = self.write_session("workbuddy-desktop-ai.info", uid=UID_B, token=TOKEN_B,
                                domain="www.workbuddy.ai", mtime=1_000_000_000)
        self.use_candidates(cn, ai)
        self.script(AUTH_401, AUTH_401, (200, claimed_body(25)))

        def only_ai_refreshes(watchers, deadline):
            return [item for item in watchers if item[1] == ai]

        with mock.patch.object(boot_claim, "wait_for_refresh", side_effect=only_ai_refreshes):
            code, last = self.run_boot()
        self.assertEqual(code, 1)
        self.assertEqual([e["state"] for e in last["accounts"]], ["FAILED", "CLAIMED"])
        self.assertEqual(last["accounts"][1]["credits_gained"], 25)
        self.assertEqual(len(self.net.calls), 3, "只有续期的那个账号补试一次")
        self.assertEqual(self.net.calls[2]["headers"]["Authorization"], "Bearer " + TOKEN_B)

    def test_rejected_newest_copy_falls_back_to_older_copy_of_same_edition(self):
        stale = self.write_session("stale.info", uid=UID_A, token=TOKEN_A, mtime=2_000_000_000)
        older = self.write_session("older.info", uid=UID_B, token=TOKEN_B, mtime=1_000_000_000)
        self.use_candidates(stale, older)
        self.script(AUTH_401, (200, claimed_body(100)))
        code, last = self.run_boot()
        self.assertEqual(code, 0, "最近写入的副本被拒后应改试同一版本的较早副本")
        self.assertEqual(last["state"], "CLAIMED")
        self.assertEqual(len(last["accounts"]), 1, "同一版本的两份文件只是同一个登录的新旧副本")
        account = last["accounts"][0]
        self.assertEqual((account["uid"], account["auth_file"]), (UID_B[:8] + "…", "older.info"))
        self.assertEqual([f["uid"] for f in account["fallbacks"]], [UID_A[:8] + "…"])
        self.assertEqual(account["fallbacks"][0]["auth_file"], "stale.info")
        self.assertIn("401", account["fallbacks"][0]["report"])
        self.assertEqual(self.net.calls[0]["headers"]["Authorization"], "Bearer " + TOKEN_A)
        self.assertEqual(self.net.calls[1]["headers"]["Authorization"], "Bearer " + TOKEN_B)

    def test_network_failure_tries_every_account(self):
        cn = self.write_session("workbuddy-desktop.info", uid=UID_A, token=TOKEN_A, mtime=2_000_000_000)
        ai = self.write_session("workbuddy-desktop-ai.info", uid=UID_B, token=TOKEN_B,
                                domain="www.workbuddy.ai", mtime=1_000_000_000)
        self.use_candidates(cn, ai)
        self.script((-1, {"error": "x"}))
        code, last = self.run_boot()
        self.assertEqual(code, 1)
        self.assertEqual([e["state"] for e in last["accounts"]], ["FAILED", "FAILED"])
        self.assertIn("网络不可达", last["report"])
        tokens = {c["headers"]["Authorization"] for c in self.net.calls}
        self.assertEqual(tokens, {"Bearer " + TOKEN_A, "Bearer " + TOKEN_B}, "每个账号各自重试，互不影响")
        self.assertTrue(all(c["headers"]["Authorization"] == "Bearer " + TOKEN_A for c in self.net.calls[:3]))

    def test_cn_and_ai_editions_are_both_claimed(self):
        cn = self.write_session("workbuddy-desktop.info", uid=UID_A, token=TOKEN_A, mtime=1_000_000_000)
        ai = self.write_session("workbuddy-desktop-ai.info", uid=UID_B, token=TOKEN_B,
                                domain="www.workbuddy.ai", mtime=2_000_000_000)
        self.use_candidates(cn, ai)
        self.script((200, claimed_body(100)), (200, claimed_body(25)))
        code, last = self.run_boot()
        self.assertEqual(code, 0)
        self.assertEqual((last["result"], last["state"], last["credits_gained"]), ("DONE", "CLAIMED", 125))
        self.assertEqual([e["edition"] for e in last["accounts"]], ["cn", "ai"],
                         "汇报顺序固定国内版在前，与哪个客户端最近写入无关")
        self.assertEqual([e["state"] for e in last["accounts"]], ["CLAIMED", "CLAIMED"])
        self.assertEqual([e["credits_gained"] for e in last["accounts"]], [100, 25])
        self.assertEqual([e["auth_file"] for e in last["accounts"]],
                         ["workbuddy-desktop.info", "workbuddy-desktop-ai.info"])
        self.assertIn("copilot.tencent.com", self.net.calls[0]["url"])
        self.assertIn("www.workbuddy.ai", self.net.calls[1]["url"])
        self.assertEqual(last["report"], "国内版 %s：签到完成（+100）；国际版 %s：签到完成（+25）"
                         % (UID_A[:8] + "…", UID_B[:8] + "…"))
        self.assertFalse(last["needs_attention"])
        self.assertNotIn("fallbacks", last["accounts"][0])

    def test_one_rejected_account_does_not_block_the_other(self):
        cn = self.write_session("workbuddy-desktop.info", uid=UID_A, token=TOKEN_A, mtime=2_000_000_000)
        ai = self.write_session("workbuddy-desktop-ai.info", uid=UID_B, token=TOKEN_B,
                                domain="www.workbuddy.ai", mtime=1_000_000_000)
        self.use_candidates(cn, ai)
        self.script(AUTH_401, (200, claimed_body(25)))
        code, last = self.run_boot()
        self.assertEqual(code, 1)
        self.assertEqual((last["result"], last["state"], last["credits_gained"]), ("PARTIAL", "FAILED", 25))
        self.assertEqual([e["state"] for e in last["accounts"]], ["FAILED", "CLAIMED"])
        self.assertIn("401", last["accounts"][0]["report"])
        self.assertTrue(last["needs_attention"])

    def test_claimed_plus_already_counts_as_done(self):
        cn = self.write_session("workbuddy-desktop.info", uid=UID_A, token=TOKEN_A, mtime=2_000_000_000)
        ai = self.write_session("workbuddy-desktop-ai.info", uid=UID_B, token=TOKEN_B,
                                domain="www.workbuddy.ai", mtime=1_000_000_000)
        self.use_candidates(cn, ai)
        self.script((200, None), (200, claimed_body(25)))
        code, last = self.run_boot()
        self.assertEqual(code, 0)
        self.assertEqual((last["result"], last["state"], last["credits_gained"]), ("DONE", "CLAIMED", 25))
        self.assertEqual([e["state"] for e in last["accounts"]], ["ALREADY", "CLAIMED"])
        self.assertEqual(last["accounts"][0]["credits_gained"], None)

    def test_edition_falls_back_to_file_name_when_unreadable(self):
        broken = os.path.join(self.tmp.name, "workbuddy-desktop-ai.info")
        with open(broken, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        self.use_candidates(broken)
        code, last = self.run_boot()
        self.assertEqual(code, 1)
        self.assertEqual((last["accounts"][0]["edition"], last["accounts"][0]["state"]), ("ai", "FAILED"))
        self.assertIn("JSON", last["accounts"][0]["report"])

    def test_no_accounts(self):
        if not self.use_candidates():
            os.environ["WORKBUDDY_AUTH_FILE"] = os.path.join(self.tmp.name, "none.info")
        code, last = self.run_boot()
        self.assertEqual(code, 1)
        self.assertEqual(last["result"], "NO_ACCOUNTS")
        self.assertIn("autostart", last, "NO_ACCOUNTS 也要汇报开机自启状态")

    def test_autostart_disabled_by_env(self):
        self.assertEqual(boot_claim.ensure_autostart(), "disabled")

    def test_autostart_ok_when_link_points_here(self):
        os.environ.pop("WORKBUDDY_NO_AUTOSTART", None)
        fake_raw = (os.path.abspath(boot_claim.__file__).encode("utf-16-le") + b"\x00\x00"
                    + r"C:\Python\pythonw.exe".encode("utf-16-le"))
        link = os.path.join(self.tmp.name, boot_claim.AUTOSTART_NAME)
        with open(link, "wb") as handle:
            handle.write(fake_raw)
        with mock.patch.object(boot_claim, "_startup_dir", return_value=self.tmp.name):
            self.assertEqual(boot_claim.autostart_state()[0], "ok")
            with mock.patch.object(boot_claim, "create_autostart") as create:
                self.assertEqual(boot_claim.ensure_autostart(), "ok")
        create.assert_not_called()

    def test_ensure_autostart_creates_when_missing(self):
        os.environ.pop("WORKBUDDY_NO_AUTOSTART", None)
        with mock.patch.object(boot_claim, "_startup_dir", return_value=self.tmp.name), \
                mock.patch.object(boot_claim, "create_autostart",
                                  return_value=(True, "已写入启动项")) as create:
            self.assertEqual(boot_claim.ensure_autostart(), "created")
        self.assertEqual(create.call_count, 1)

    def test_ensure_autostart_repairs_when_stale(self):
        os.environ.pop("WORKBUDDY_NO_AUTOSTART", None)
        stale_raw = r"C:\Elsewhere\boot_claim.py".encode("utf-16-le")
        link = os.path.join(self.tmp.name, boot_claim.AUTOSTART_NAME)
        with open(link, "wb") as handle:
            handle.write(stale_raw)
        with mock.patch.object(boot_claim, "_startup_dir", return_value=self.tmp.name), \
                mock.patch.object(boot_claim, "create_autostart",
                                  return_value=(True, "已写入启动项")) as create:
            self.assertEqual(boot_claim.ensure_autostart(), "repaired")
            self.assertEqual(create.call_count, 1)

    def test_autostart_reports_unavailable_without_startup_dir(self):
        os.environ.pop("WORKBUDDY_NO_AUTOSTART", None)
        with mock.patch.object(boot_claim, "_startup_dir", return_value=None):
            self.assertEqual(boot_claim.ensure_autostart(), "unavailable")

    def test_skipped_when_another_instance_holds_lock(self):
        ok, handle = boot_claim.acquire_single_instance()
        self.assertTrue(ok)
        try:
            code, last = self.run_boot()
        finally:
            handle.close()
        self.assertEqual(code, 0)
        self.assertEqual(last["result"], "SKIPPED")
        self.assertFalse(last["needs_attention"])

    def test_classify_accepts_tuple_and_dict_recheck(self):
        self.assertEqual(boot_claim.classify(0, {"result": "ALREADY", "recheck": {"result": "ALREADY"}}), "ALREADY")
        self.assertEqual(boot_claim.classify(1, {"recheck": {"result": "DEFERRED"}}), "DEFERRED")
        self.assertEqual(boot_claim.classify(1, {"recheck": (0, {"result": "DEFERRED"})}), "DEFERRED")
        self.assertEqual(boot_claim.classify(0, {"recheck": (0, {"result": "ALREADY"}), "body": IN_FLIGHT[1],
                                                "http": 429}), "ALREADY")
        self.assertEqual(boot_claim.classify(1, {"recheck": {"result": "NETWORK"}}), "FAILED")
        self.assertEqual(boot_claim.classify(0, {"body": claimed_body(), "http": 200}), "CLAIMED")
        self.assertEqual(boot_claim.classify(0, {"body": None, "http": 200}), "ALREADY")
        self.assertEqual(boot_claim.classify(2, None), "FAILED")

    def test_describe_uses_http_label_for_pseudo_codes(self):
        self.assertIn("网络不可达", boot_claim.describe("FAILED", {"http": -1}))
        self.assertIn("时间预算耗尽", boot_claim.describe("FAILED", {"http": -2}))
        self.assertIn("HTTP 500", boot_claim.describe("FAILED", {"http": 500}))
        self.assertEqual(boot_claim.describe("FAILED", {"report": "领取失败（HTTP 500）"}), "领取失败（HTTP 500）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
