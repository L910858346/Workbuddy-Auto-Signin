"""WorkBuddy 每日签到自动领取脚本。

协议：MIT

读取本机 WorkBuddy 桌面端的登录会话，调用其签到接口自动领取每日积分：
  POST {endpoint}/v2/billing/meter/checkin-activity-status  查询签到状态
  POST {endpoint}/v2/billing/meter/daily-checkin            领取今日积分

响应契约：
  - 领取成功 : 含 credit 字段，如 {"credit": 100}
  - 今日已签 : null 或 HTTP 400 + {"code":10001,"msg":"今天已签到，请明天再来"}
               幂等，两种形态都按"已签"处理，不计失败
  - 正在处理 : HTTP 429 + {"code":10001,"msg":"请求处理中，请勿重复操作"}
               同一笔领取的并发保护。回查成功后，已签记为 ALREADY，仍未签记为 DEFERRED。
               回查失败时记录回查的实际错误。
  - 业务错误 : {"code": ..., "msg": ...}
  - 认证拒绝 : HTTP 401；HTTP 403 单独作为权限/业务拒绝处理

签到接口由桌面端行为分析得来，服务端改版后可能失效。

凭据文件由桌面端登录后自动写入；脚本按平台自动探测，或用环境变量
WORKBUDDY_AUTH_FILE 指定。任何模式下都不会打印令牌，可安全分享。

用法：
  python boot_claim.py            # 开机自启的一次性领取：只领客户端当前登录的账号，完成后自行退出
  python signin.py claim          # 仅领取签到（默认当前登录账号，调试，幂等）
  python signin.py status         # 仅查签到状态（调试）
  python signin.py doctor         # 离线检查凭据格式与运行时能力，不解密、不联网

本项目只领客户端**当前登录**的那一个账号：一台机器同一时刻只有一份登录态，
所以不做多账号并发领取。不写 --account 时，claim/status/all/doctor 都用当前登录。

本项目只做开机一次性领取，不包含定时任务与成长中心流程：
  auto / silent / growth / silent-poll / silent-growth 这几个命令名已停用，
  执行只会返回 REMOVED，不发任何请求。

账号绑定（bind / accounts / use / unbind）已整体移除：脚本只读客户端当前登录的那份凭据，
没有任何账号清单或快照，换账号后下次运行自动跟随。
"""

import base64
import json
import ntpath
import os
import plistlib
import re
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import urllib.parse
from contextlib import closing
from datetime import datetime

DEFAULT_ENDPOINT = "https://copilot.tencent.com"
AUTH_BASENAME = os.path.join("CodeBuddyExtension", "Data", "Public", "auth", "workbuddy-desktop.info")
# WorkBuddy AI 版（Windows 实测 5.9.4）：凭据 JSON 结构与国内版相同，但文件名带 -ai 后缀、
# 不写 auth.endpoint，只用 auth.domain = "www.workbuddy.ai" 标明后端；客户端装在
# WorkBuddyAI\WorkBuddyAI.exe，卸载项名为 "WorkBuddy AI <版本>"。加密信封要由写出它的那个
# 客户端解密（两版客户端各自持有密钥），因此运行时查找也按版本区分。
AI_AUTH_BASENAME = os.path.join("CodeBuddyExtension", "Data", "Public", "auth", "workbuddy-desktop-ai.info")
AI_DOMAIN = "www.workbuddy.ai"
AI_ENDPOINT = "https://www.workbuddy.ai"
EDITION_CN = "cn"
EDITION_AI = "ai"
RUNTIME_LAYOUTS = {
    # 版本 -> (安装目录名, 可执行文件名, 卸载项 DisplayName 正则)
    EDITION_CN: ("WorkBuddy", "WorkBuddy.exe",
                 r"WorkBuddy(?:\s+\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.-]+)?)?"),
    EDITION_AI: ("WorkBuddyAI", "WorkBuddyAI.exe",
                 r"WorkBuddy\s*AI(?:\s+\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.-]+)?)?"),
}
# Linux 没有桌面端，入口是 CodeBuddy CLI；它写出的凭据文件名不同、放在 XDG 数据目录
# （实测：~/.local/share/CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info，
#  JSON 结构与桌面端一致，签到接口照常工作）
CLI_AUTH_BASENAME = os.path.join("CodeBuddyExtension", "Data", "Public", "auth",
                                 "Tencent-Cloud.coding-copilot.info")

# 伪 HTTP 码：区分"没拿到响应"的两种原因
CODE_NO_NETWORK = -1   # 连不上/超时
CODE_BUDGET_OUT = -2   # 本次运行的时间预算已耗尽，主动放弃后续请求

# 进程若被系统强杀，emit 还没执行，当天日志就整条丢失。这里自设更小的预算，
# 确保总能走到写日志那一步：签到任务上限 PT10M，留 60s 给解释器启动与收尾。
DEFAULT_BUDGET_SECONDS = 420.0
MAX_BUDGET_SECONDS = 540.0          # 600s - 60s
REQUEST_TIMEOUT = 30
# 网络类失败的退避节奏（秒）。开机自启最容易撞上的就是"刚登录/刚唤醒"：WiFi 重连、
# DHCP 续租、VPN 拨通往往要几十秒。退避到分钟级才真正跨得过这个窗口：最多 6 次尝试
# 摊开约 3.5 分钟，仍在预算内。实际跑几轮由剩余预算决定（见 _request_with_retry）。
NETWORK_RETRY_DELAYS = (5, 15, 30, 60, 90)
# 5xx 是服务端抖动，不是本机网络没就绪，短促重试即可——干等几分钟既救不了它，
# 还会把预算耗光。
SERVER_RETRY_DELAYS = (3, 10)
_started_at = None
_budget_seconds = DEFAULT_BUDGET_SECONDS
_config_warning = None   # 配置非法时的告警，由 emit 统一带进输出

# ---- 单账号：只认桌面端当前登录的那份凭据 ----
# 桌面端同一时刻只保存一份令牌，所以脚本不保存快照、不做账号清单，也不做手动绑定：
# 每次运行都重新读取客户端写出的那份登录文件，换账号后自动跟随。
# 服务端说「请求处理中」时，等它落库再回查签到状态的时间。
CLAIM_IN_FLIGHT_WAIT = 3.0

AUTH_HELPER_TIMEOUT = 10.0
AUTH_INPUT_LIMIT = 65536
AUTH_OUTPUT_LIMIT = 65536
TOKEN_LIMIT = 32768
_sensitive_values = set()
AUTH_REASONS = {
    "INVALID_FORMAT": "登录凭据格式无效，请检查凭据来源和客户端版本",
    "UID_MISMATCH": "凭据身份与账号不一致，请在桌面端重新登录后再运行",
    "UNSUPPORTED_ENVELOPE": "尚不支持此加密凭据格式，请更新脚本；重新登录不会改变加密格式",
    "RUNTIME_NOT_FOUND": "未找到 WorkBuddy 客户端，请用 WORKBUDDY_EXE 指定其可执行文件",
    "INVALID_RUNTIME_PATH": "WORKBUDDY_EXE 不是可用的可执行文件，请核对路径",
    "RUNTIME_UNAVAILABLE": "客户端运行时不支持所需的原生存储接口，请检查客户端和脚本版本",
    "KEY_MISMATCH": "凭据与所选客户端的密钥不匹配，请用 WORKBUDDY_EXE 指定对应客户端",
    "DECRYPT_FAILED": "加密凭据认证失败，请检查客户端版本及凭据是否完整",
    "HELPER_TIMEOUT": "凭据处理超时，已停止子进程，请稍后重试",
    "HELPER_PROTOCOL": "客户端凭据助手返回无效结果，请检查客户端和脚本版本",
}

# Fixed code only in argv; the encrypted field travels over stdin. Build material
# never leaves this process. Only sym-v1 / field / suite 1 is supported.
AUTH_HELPER_JS = r"""
'use strict';
const crypto = require('crypto');
const inputLimit = 65536;
const failure = reason => { throw {reason}; };
const object = x => x !== null && typeof x === 'object' && !Array.isArray(x);
function base64(value, length) {
  if (typeof value !== 'string' || value.length > inputLimit) failure('INVALID_FORMAT');
  const bytes = Buffer.from(value, 'base64');
  if (bytes.toString('base64') !== value || (length !== undefined && bytes.length !== length))
    failure('INVALID_FORMAT');
  return bytes;
}
function utf8(bytes) {
  const text = bytes.toString('utf8');
  if (!Buffer.from(text, 'utf8').equals(bytes)) failure('INVALID_FORMAT');
  return text;
}
function decode(value) {
  if (!object(value) || Object.keys(value).sort().join(',') !== '$wbEncrypted,envelope' || value.$wbEncrypted !== 1)
    failure('UNSUPPORTED_ENVELOPE');
  let envelope;
  try { envelope = JSON.parse(utf8(base64(value.envelope))); }
  catch (e) { failure(e.reason || 'INVALID_FORMAT'); }
  if (!object(envelope) || !Number.isInteger(envelope.suite)) failure('INVALID_FORMAT');
  if (envelope.suite !== 1) failure('UNSUPPORTED_ENVELOPE');
  if (Object.keys(envelope).sort().join(',') !== 'authTag,ciphertext,keyId,nonce,suite' ||
      typeof envelope.keyId !== 'string' || !/^[0-9a-f]{16}$/.test(envelope.keyId)) failure('INVALID_FORMAT');
  return {keyId: envelope.keyId, nonce: base64(envelope.nonce, 12),
    tag: base64(envelope.authTag, 16), ciphertext: base64(envelope.ciphertext)};
}
function nativeStorage() {
  try {
    const storage = process._linkedBinding('electron_browser_workbuddy_storage');
    if (typeof storage.loggerGet !== 'function') failure('RUNTIME_UNAVAILABLE');
    return storage;
  } catch (_) { failure('RUNTIME_UNAVAILABLE'); }
}
function decrypt(envelope) {
  let payload;
  try { payload = JSON.parse(nativeStorage().loggerGet()); }
  catch (_) { failure('RUNTIME_UNAVAILABLE'); }
  let key;
  let plaintext;
  try {
    if (!object(payload) || payload.version !== 1) failure('RUNTIME_UNAVAILABLE');
    let secret;
    try { secret = base64(payload.atRestSecretKey, 32); }
    catch (_) { failure('RUNTIME_UNAVAILABLE'); }
    const empty = secret.every(b => b === 0);
    secret.fill(0);
    if (empty) failure('RUNTIME_UNAVAILABLE');
    key = crypto.createHash('sha256').update(payload.atRestSecretKey, 'utf8').digest();
    payload = null;
    if (crypto.createHash('sha256').update(key).digest('hex').slice(0, 16) !== envelope.keyId)
      failure('KEY_MISMATCH');
    const lp = s => {
      const bytes = Buffer.from(s, 'utf8');
      const length = Buffer.alloc(4); length.writeUInt32BE(bytes.length);
      return Buffer.concat([length, bytes]);
    };
    const aad = Buffer.concat([Buffer.from('WB-AAD\0', 'ascii'), Buffer.from([1]),
      lp('WBEV1'), lp('sym-v1'), Buffer.from([0, 0, 0, 1]), lp(envelope.keyId), Buffer.from([2, 0, 0])]);
    try {
      const cipher = crypto.createDecipheriv('aes-256-gcm', key, envelope.nonce, {authTagLength: 16});
      cipher.setAAD(aad); cipher.setAuthTag(envelope.tag);
      plaintext = Buffer.concat([cipher.update(envelope.ciphertext), cipher.final()]);
    } catch (_) { failure('DECRYPT_FAILED'); }
    const token = utf8(plaintext);
    if (!token.length || token.length > 32768 || !/^[A-Za-z0-9._~+\/-]+=*$/.test(token))
      failure('INVALID_FORMAT');
    return token;
  } finally {
    if (key) key.fill(0);
    if (plaintext) plaintext.fill(0);
  }
}
let chunks = [], size = 0;
function reply(value) {
  process.stdout.write(JSON.stringify({version: 1, ...value}), () => process.exit(value.ok ? 0 : 1));
}
process.stdin.on('data', chunk => {
  size += chunk.length;
  if (size > inputLimit) reply({ok: false, reason: 'INVALID_FORMAT'});
  else chunks.push(chunk);
});
process.stdin.on('error', () => reply({ok: false, reason: 'HELPER_PROTOCOL'}));
process.stdin.on('end', () => {
  try {
    const request = JSON.parse(utf8(Buffer.concat(chunks))); chunks = [];
    if (!object(request) || request.version !== 1) failure('HELPER_PROTOCOL');
    if (request.operation === 'probe') {
      nativeStorage();
      if (!crypto.getCiphers().includes('aes-256-gcm')) failure('RUNTIME_UNAVAILABLE');
      reply({ok: true, electron: process.versions.electron || 'unknown'});
    } else if (request.operation === 'decrypt') {
      reply({ok: true, accessToken: decrypt(decode(request.value))});
    } else failure('HELPER_PROTOCOL');
  } catch (e) {
    const reasons = ['INVALID_FORMAT','UNSUPPORTED_ENVELOPE','RUNTIME_UNAVAILABLE',
      'KEY_MISMATCH','DECRYPT_FAILED','HELPER_PROTOCOL'];
    reply({ok: false, reason: reasons.includes(e.reason) ? e.reason : 'HELPER_PROTOCOL'});
  }
});
"""


class AuthError(Exception):
    """Only fixed, non-sensitive messages may cross the credential boundary."""

    def __init__(self, reason, result="AUTH_ERROR"):
        self.reason = reason
        self.result = result
        super().__init__(AUTH_REASONS.get(reason, "本地未找到有效登录会话，请先登录客户端"))

    def output(self):
        return {"result": self.result, "reason": self.reason,
                "report": str(self), "needs_attention": True}


def _valid_token(token):
    return (isinstance(token, str) and 0 < len(token) <= TOKEN_LIMIT
            and re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token) is not None)


def _session_edition(session):
    """凭据属于哪一版客户端。只看 auth.domain 与显式 endpoint 的主机名，不解密、不联网。"""
    auth = session.get("auth") if isinstance(session, dict) else None
    if not isinstance(auth, dict):
        return EDITION_CN
    domain = auth.get("domain")
    if isinstance(domain, str) and domain.casefold() == AI_DOMAIN:
        return EDITION_AI
    endpoint = auth.get("endpoint")
    if isinstance(endpoint, str) and endpoint:
        try:
            if (urllib.parse.urlsplit(endpoint).hostname or "").casefold() == AI_DOMAIN:
                return EDITION_AI
        except ValueError:
            pass
    return EDITION_CN


def session_endpoint(session):
    """会话实际使用的服务地址：显式 endpoint 优先；缺省时按客户端版本取默认值。"""
    auth = session.get("auth") or {}
    default = AI_ENDPOINT if _session_edition(session) == EDITION_AI else DEFAULT_ENDPOINT
    return (auth.get("endpoint") or default).rstrip("/")


def _validate_session(session):
    if not isinstance(session, dict):
        raise AuthError("INVALID_FORMAT")
    for field in ("auth", "account"):
        if session.get(field) is None:
            raise AuthError("MISSING_SESSION", "NO_SESSION")
        if not isinstance(session[field], dict):
            raise AuthError("INVALID_FORMAT")
    if session["auth"].get("accessToken") in (None, "") or session["account"].get("uid") in (None, ""):
        raise AuthError("MISSING_SESSION", "NO_SESSION")
    for source, fields in ((session["account"], ("uid", "enterpriseId")),
                           (session["auth"], ("domain",))):
        for field in fields:
            value = source.get(field)
            if value not in (None, "") and (not isinstance(value, str) or
                                      re.fullmatch(r"[\x21-\x7e]{1,2048}", value) is None):
                raise AuthError("INVALID_FORMAT")
    endpoint = session["auth"].get("endpoint")
    if endpoint in (None, ""):
        endpoint = AI_ENDPOINT if _session_edition(session) == EDITION_AI else DEFAULT_ENDPOINT
    if not isinstance(endpoint, str) or re.search(r"[\s\x00-\x1f\x7f]", endpoint):
        raise AuthError("INVALID_FORMAT")
    try:
        parsed = urllib.parse.urlsplit(endpoint)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError()
        parsed.port  # Validate an explicitly supplied port without logging the URL.
    except ValueError:
        raise AuthError("INVALID_FORMAT") from None


def _token_format(value):
    if isinstance(value, str):
        if not _valid_token(value):
            raise AuthError("INVALID_FORMAT")
        return "plaintext"
    if not isinstance(value, dict):
        raise AuthError("INVALID_FORMAT")
    if (set(value) != {"$wbEncrypted", "envelope"} or
            type(value.get("$wbEncrypted")) is not int or value["$wbEncrypted"] != 1):
        raise AuthError("UNSUPPORTED_ENVELOPE")
    try:
        encoded = value["envelope"]
        if not isinstance(encoded, str) or not 0 < len(encoded) <= AUTH_INPUT_LIMIT - 1024:
            raise ValueError()
        raw = base64.b64decode(encoded, validate=True)
        if base64.b64encode(raw).decode("ascii") != encoded:
            raise ValueError()
        envelope = json.loads(raw.decode("utf-8"))
        if not isinstance(envelope, dict) or type(envelope.get("suite")) is not int:
            raise ValueError()
        if envelope["suite"] != 1:
            raise AuthError("UNSUPPORTED_ENVELOPE")
        if set(envelope) != {"suite", "keyId", "nonce", "authTag", "ciphertext"}:
            raise ValueError()
        if not isinstance(envelope["keyId"], str) or not re.fullmatch(r"[0-9a-f]{16}", envelope["keyId"]):
            raise ValueError()
        for field, length in (("nonce", 12), ("authTag", 16), ("ciphertext", None)):
            data = envelope[field]
            if not isinstance(data, str):
                raise ValueError()
            decoded = base64.b64decode(data, validate=True)
            if base64.b64encode(decoded).decode("ascii") != data or (length is not None and len(decoded) != length):
                raise ValueError()
        return "sym-v1"
    except (ValueError, TypeError, KeyError):
        raise AuthError("INVALID_FORMAT") from None


def _mac_runtime(bundle):
    try:
        with open(os.path.join(bundle, "Contents", "Info.plist"), "rb") as f:
            name = plistlib.load(f).get("CFBundleExecutable")
        if not isinstance(name, str) or not name or name in (".", "..") or "/" in name or "\\" in name:
            return None
        return os.path.join(bundle, "Contents", "MacOS", name)
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _registry_text(registry, key, field):
    """Read only string registry values; expand REG_EXPAND_SZ using Windows."""
    try:
        value, kind = registry.QueryValueEx(key, field)
        if not isinstance(value, str) or kind not in (registry.REG_SZ, registry.REG_EXPAND_SZ):
            return None
        if kind == registry.REG_EXPAND_SZ:
            value = registry.ExpandEnvironmentStrings(value)
        return value
    except OSError:
        return None


def _registry_runtime_path(value, icon=False, exe="WorkBuddy.exe"):
    """Parse a directory or DisplayIcon; never interpret an uninstall command."""
    if not isinstance(value, str) or re.search(r"[\x00-\x1f\x7f]", value):
        return None
    value = value.strip()
    if value.startswith('"'):
        suffix = r"(?:\s*,\s*-?\d+)?" if icon else ""
        match = re.fullmatch(r'"([^"]+)"' + suffix, value)
        if not match:
            return None
        value = match[1]
    elif '"' in value:
        return None
    elif icon:
        # Only remove the trailing resource index; commas can belong to folders.
        value = re.sub(r",\s*-?\d+$", "", value).rstrip()
    if not ntpath.splitdrive(value)[0] or not ntpath.isabs(value):
        return None
    if not icon:
        value = ntpath.join(value, exe)
    value = ntpath.normpath(value)
    if ntpath.basename(value).casefold() != exe.casefold():
        return None
    return value


def _windows_registry_runtimes(edition=EDITION_CN):
    """Yield existing clients from user/machine uninstall entries, lazily.

    Keep the import and all platform-specific constants inside this Windows-only
    fallback so importing the script on macOS/Linux needs no winreg module.
    """
    if sys.platform != "win32":
        return
    try:
        import winreg
    except ImportError:
        return
    _, exe, display_name = RUNTIME_LAYOUTS[edition]
    subkey = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    seen = set()
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ | view) as root:
                    count = winreg.QueryInfoKey(root)[0]
                    for index in range(count):
                        try:
                            with winreg.OpenKey(root, winreg.EnumKey(root, index),
                                                0, winreg.KEY_READ | view) as entry:
                                name = _registry_text(winreg, entry, "DisplayName")
                                if not name or not re.fullmatch(display_name, name.strip(), re.IGNORECASE):
                                    continue
                                # A stale InstallLocation must not mask a valid DisplayIcon.
                                for field in ("InstallLocation", "DisplayIcon"):
                                    path = _registry_runtime_path(
                                        _registry_text(winreg, entry, field), icon=field == "DisplayIcon",
                                        exe=exe)
                                    if path and ntpath.normcase(path) not in seen:
                                        seen.add(ntpath.normcase(path))
                                        if os.path.isfile(path):
                                            yield path
                        except OSError:
                            # Deleted entries and access-denied subkeys are normal.
                            continue
            except OSError:
                continue


def _parse_semver(text):
    if not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,8}){1,3}", text):
        return None
    return tuple(int(part) for part in text.split("."))


def _read_version_dir_executable(versions_dir, version, exe_name):
    candidate = os.path.join(versions_dir, version, exe_name)
    if (os.path.isfile(candidate) and (os.name == "nt" or os.access(candidate, os.X_OK))
            and os.path.normcase(os.path.realpath(candidate)) == os.path.normcase(candidate)):
        return candidate
    return None


def _resolve_versioned_runtime(exe_path):
    """Find the Windows client binary in the active version directory."""
    root = os.path.realpath(os.path.dirname(exe_path))
    versions_dir = os.path.join(root, "versions")
    if not os.path.isdir(versions_dir):
        return exe_path
    stem, ext = os.path.splitext(os.path.basename(exe_path))
    exe_name = stem + "-app" + ext
    try:
        with open(os.path.join(root, "activation.record"), "r", encoding="utf-8") as f:
            lines = f.read(4096).splitlines()
        if len(lines) >= 4 and lines[0] == "WB-ACTIVATION-1" and _parse_semver(lines[3]):
            found = _read_version_dir_executable(versions_dir, lines[3], exe_name)
            if found:
                return found
    except (OSError, UnicodeError):
        pass

    try:
        versions = [(number, name) for name in os.listdir(versions_dir)
                    if (number := _parse_semver(name))]
    except OSError:
        return exe_path
    for _, name in sorted(versions, reverse=True):
        found = _read_version_dir_executable(versions_dir, name, exe_name)
        if found:
            return found
    return exe_path


def _runtime_version_info(runtime_path):
    ver_dir = os.path.dirname(runtime_path)
    is_versioned = os.path.basename(os.path.dirname(ver_dir)).casefold() == "versions"
    version = os.path.basename(ver_dir)
    return is_versioned, version if is_versioned and _parse_semver(version) else None


def _parse_helper_reply(raw_bytes):
    """Parse JSON helper reply from stdout, tolerating launcher prefix log lines."""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeError:
        raise AuthError("HELPER_PROTOCOL") from None
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(obj, dict) and type(obj.get("version")) is int and obj["version"] == 1:
            return obj
    raise AuthError("HELPER_PROTOCOL")


def find_workbuddy_runtime(edition=EDITION_CN):
    """找与凭据同版本的客户端运行时。WORKBUDDY_EXE 显式指定时始终优先。

    国内版与 AI 版互不回退：另一版客户端解不开这份信封（只会得到 KEY_MISMATCH），
    找不到时如实报告 RUNTIME_NOT_FOUND 更容易排查。macOS 暂只支持国内版的 WorkBuddy.app。
    """
    override = os.environ.get("WORKBUDDY_EXE")
    if override:
        path = os.path.abspath(os.path.expanduser(override))
        if not os.path.isfile(path) or (os.name != "nt" and not os.access(path, os.X_OK)):
            raise AuthError("INVALID_RUNTIME_PATH")
        return path
    home = os.path.expanduser("~")
    candidates = []
    if sys.platform == "win32":
        folder, exe, _ = RUNTIME_LAYOUTS[edition]
        local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        candidates.append(os.path.join(local, "Programs", folder, exe))
        for name in ("ProgramFiles", "ProgramFiles(x86)"):
            if os.environ.get(name):
                candidates.append(os.path.join(os.environ[name], folder, exe))
    elif sys.platform == "darwin" and edition == EDITION_CN:
        candidates = [_mac_runtime(os.path.join(root, "WorkBuddy.app"))
                      for root in ("/Applications", os.path.join(home, "Applications"))]
    for path in candidates:
        if path and os.path.isfile(path) and (os.name == "nt" or os.access(path, os.X_OK)):
            runtime = os.path.abspath(path)
            return _resolve_versioned_runtime(runtime) if sys.platform == "win32" else runtime
    if sys.platform == "win32":
        with closing(_windows_registry_runtimes(edition)) as entries:
            registered = next(entries, None)
        if registered:
            return _resolve_versioned_runtime(registered)
    raise AuthError("RUNTIME_NOT_FOUND")


def _run_auth_helper(exe, request):
    """Bound every pipe and deadline; never include captured data in exceptions."""
    data = json.dumps(dict(request, version=1), ensure_ascii=True).encode("ascii")
    if len(data) > AUTH_INPUT_LIMIT:
        raise AuthError("INVALID_FORMAT")
    timeout = min(AUTH_HELPER_TIMEOUT, _budget_left())
    if timeout <= 0:
        raise AuthError("HELPER_TIMEOUT")
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("NODE_", "ELECTRON_", "WORKBUDDY_"))}
    env["ELECTRON_RUN_AS_NODE"] = "1"
    try:
        process = subprocess.Popen([exe, "-e", AUTH_HELPER_JS], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=env, shell=False,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        raise AuthError("RUNTIME_UNAVAILABLE") from None
    output = {}
    failed = threading.Event()

    def read_pipe(name, pipe, limit):
        try:
            captured = pipe.read(limit + 1)
            if len(captured) > limit:
                failed.set()
                process.kill()
            else:
                output[name] = captured
        except OSError:
            failed.set()

    def write_pipe():
        try:
            process.stdin.write(data)
            process.stdin.close()
        except OSError:
            failed.set()

    workers = [threading.Thread(target=read_pipe, args=("stdout", process.stdout, AUTH_OUTPUT_LIMIT), daemon=True),
               threading.Thread(target=read_pipe, args=("stderr", process.stderr, 8192), daemon=True),
               threading.Thread(target=write_pipe, daemon=True)]
    deadline = time.monotonic() + timeout
    try:
        for worker in workers:
            worker.start()
        try:
            process.wait(timeout=max(0.001, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise AuthError("HELPER_TIMEOUT") from None
        for worker in workers:
            worker.join(max(0, deadline - time.monotonic()))
        if any(worker.is_alive() for worker in workers):
            raise AuthError("HELPER_TIMEOUT")
        if failed.is_set():
            raise AuthError("HELPER_PROTOCOL")
        reply = _parse_helper_reply(output.get("stdout", b""))
        if reply.get("ok") is False and process.returncode == 1:
            reason = reply.get("reason")
            raise AuthError(reason if isinstance(reason, str) and reason in AUTH_REASONS else "HELPER_PROTOCOL")
        if reply.get("ok") is not True or process.returncode != 0:
            raise AuthError("HELPER_PROTOCOL")
        if request["operation"] == "decrypt":
            if set(reply) != {"version", "ok", "accessToken"} or not _valid_token(reply.get("accessToken")):
                raise AuthError("HELPER_PROTOCOL")
        elif (set(reply) != {"version", "ok", "electron"} or not isinstance(reply.get("electron"), str)
              or re.fullmatch(r"[0-9A-Za-z.+-]{1,64}", reply["electron"]) is None):
            raise AuthError("HELPER_PROTOCOL")
        return reply
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        for worker in workers:
            if worker.ident is not None:
                worker.join(1)
        # Avoid blocking on a pipe held by an incompatible runtime's descendant.
        if not any(worker.is_alive() for worker in workers):
            for pipe in (process.stdin, process.stdout, process.stderr):
                pipe.close()


def resolve_session(session):
    _validate_session(session)
    token = session["auth"]["accessToken"]
    if _token_format(token) != "plaintext":
        token = _run_auth_helper(find_workbuddy_runtime(_session_edition(session)),
                                 {"operation": "decrypt", "value": token})["accessToken"]
    _sensitive_values.add(token)
    return dict(session, auth=dict(session["auth"], accessToken=token))


def run_doctor(session):
    _validate_session(session)
    kind = _token_format(session["auth"]["accessToken"])
    out = {"result": "AUTH_READY", "credential_format": kind, "needs_attention": False,
           "report": "本地凭据格式有效；未验证服务端登录状态", "online_checked": False}
    if kind == "sym-v1":
        runtime = find_workbuddy_runtime(_session_edition(session))
        probe = _run_auth_helper(runtime, {"operation": "probe"})
        is_versioned, client_version = _runtime_version_info(runtime)
        out.update(runtime=runtime, electron_version=probe["electron"],
                   versioned_runtime=is_versioned,
                   report="已识别加密凭据，运行时具备解密能力；未提取密钥、未验证解密或服务端登录状态")
        if client_version:
            out["client_version"] = client_version
    return out


def _auth_failure(code, step=None):
    """认证/权限拒绝。step 是被拒的那一步：403 光看状态码定位不到是哪个接口。"""
    if code == 401:
        result = "AUTH_REJECTED"
        report = "服务端拒绝认证（HTTP 401），请检查客户端登录状态、凭据对应的服务地址及脚本版本"
    else:
        result = "FORBIDDEN"
        report = "服务端拒绝此操作（HTTP 403），请检查账号权限或活动条件；不能据此判断登录过期"
    out = {"result": result, "http": code, "needs_attention": True,
           "report": "%s：%s" % (step, report) if step else report}
    if step:
        out["step"] = step
    return out


def _parse_budget(default=DEFAULT_BUDGET_SECONDS, maximum=MAX_BUDGET_SECONDS):
    """解析预算环境变量。非法值/越界值一律夹到安全区间——绝不能在这里抛异常。

    这段逻辑曾写在模块顶层，WORKBUDDY_BUDGET_SECONDS=abc 会让进程在 main() 的
    try/except 生效之前就崩掉，无窗口运行时当天日志整条为空。
    """
    raw = os.environ.get("WORKBUDDY_BUDGET_SECONDS")
    if not raw:
        return default, None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default, "WORKBUDDY_BUDGET_SECONDS=%r 不是数字，已回落 %s 秒" % (
            raw, int(default))
    if val <= 0:
        # "0" 是非空字符串，用 `or` 兜不住；且 0 会让每个请求都直接放弃，脚本永久失效
        return default, "WORKBUDDY_BUDGET_SECONDS=%s 必须为正数，已回落 %s 秒" % (
            raw, int(default))
    if val > maximum:
        # 上限同样是硬要求：预算过大就等于没有预算，黑洞式超时会把进程拖到被强杀，
        # 那时 emit 还没执行，日志一条都不会留下。
        return maximum, ("WORKBUDDY_BUDGET_SECONDS=%s 超过上限，已夹到 %s 秒" % (
            raw, int(maximum)))
    return val, None


def _start_budget():
    """启动预算时钟；配置非法时记下告警，由 emit 带进输出而不是静默回落。"""
    global _started_at, _budget_seconds, _config_warning
    _budget_seconds, _config_warning = _parse_budget(DEFAULT_BUDGET_SECONDS, MAX_BUDGET_SECONDS)
    _started_at = time.monotonic()


def _budget_left():
    """本次运行还剩多少秒可用于网络请求。"""
    if _started_at is None:
        return _budget_seconds
    return _budget_seconds - (time.monotonic() - _started_at)


def find_auth_file():
    """按平台探测 WorkBuddy 桌面端写出的登录凭据文件，支持环境变量覆盖。

    返回 (path_or_None, looked_in) —— looked_in 始终是脚本实际检查过的路径列表，
    供 NO_AUTH 报错时显示，避免与代码实现漂移。
    """
    override = os.environ.get("WORKBUDDY_AUTH_FILE")
    paths = find_auth_files()
    if override:
        # 环境变量优先，但文件不存在时单独报告，不给无关建议
        return (paths[0] if paths else None), [override]
    return (paths[0] if paths else None), _auth_candidates()


def _auth_candidates():
    """自动探测时依次检查的凭据路径（不管存在与否都返回，供报错时如实展示）。"""
    home = os.path.expanduser("~")
    local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    return [
        os.path.join(local, AUTH_BASENAME),                                  # Windows 桌面端
        os.path.join(local, AI_AUTH_BASENAME),                               # Windows 桌面端（AI 版）
        os.path.join(local, CLI_AUTH_BASENAME),                              # Windows CodeBuddy CLI / 插件
        os.path.join(home, "Library", "Application Support", AUTH_BASENAME),  # macOS 桌面端
        os.path.join(xdg_data, CLI_AUTH_BASENAME),                           # Linux CodeBuddy CLI
        os.path.join(home, ".config", AUTH_BASENAME),                        # Linux（旧猜测，保留）
        os.path.join(home, ".workbuddy", "auth", "workbuddy-desktop.info"),  # 兜底
    ]


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def find_auth_files():
    """返回可用的凭据文件路径，最近写入的排在最前。

    国内版与国际版（WorkBuddy AI）客户端并存时各写一份凭据；客户端每次续期令牌都会
    重写自己的文件。signin.py 的单条命令只取最近写入的一份（见 find_auth_file）；
    boot_claim.py 则按版本分组、每个版本当前登录的账号各领一次。
    环境变量 WORKBUDDY_AUTH_FILE 指定时只用它（不存在则返回空列表）。
    """
    override = os.environ.get("WORKBUDDY_AUTH_FILE")
    if override:
        return [override] if os.path.exists(override) else []
    return sorted((path for path in _auth_candidates() if os.path.exists(path)),
                  key=_mtime, reverse=True)


def load_session(auth_file):
    with open(auth_file, "r", encoding="utf-8") as f:
        return json.load(f)


def load_session_retry(auth_file, attempts=3, delay=2.0):
    """带重试的凭据读取；重试策略与 read_credential_bytes 一致。"""
    last = None
    for i in range(attempts):
        try:
            return load_session(auth_file)
        except PermissionError as e:
            last = e
            if i < attempts - 1:
                time.sleep(delay)
    raise last


# ---------------------------------------------------------------------------
# 账号标识展示
# ---------------------------------------------------------------------------
# 脚本只认桌面端当前登录的那份凭据（见 find_auth_file），不保存副本、不做账号清单。


def _uid_hint(uid):
    """对外展示只给 uid 前缀：够区分账号，又不把完整身份标识写进日志。"""
    return (uid[:8] + "…") if uid else ""


def build_headers(session):
    _validate_session(session)
    auth = session.get("auth") or {}
    account = session.get("account") or {}
    token = auth.get("accessToken")
    uid = account.get("uid")
    if not _valid_token(token):
        raise AuthError("INVALID_FORMAT")
    headers = {
        "Accept": "application/json",
        "Authorization": "Bearer %s" % token,
        "Content-Type": "application/json",
        "X-User-Id": uid,
        "User-Agent": "WorkBuddy",
    }
    if account.get("enterpriseId"):
        headers["X-Enterprise-Id"] = account["enterpriseId"]
        headers["X-Tenant-Id"] = account["enterpriseId"]
    if auth.get("domain"):
        headers["X-Domain"] = auth["domain"]
    return headers


def _request(url, headers, method="GET", payload=None, timeout=REQUEST_TIMEOUT):
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(raw)
            except Exception:
                return resp.status, {"raw": raw[:500]}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw[:500]}
    except urllib.error.URLError as e:
        return CODE_NO_NETWORK, {"error": str(e.reason)}
    except Exception as e:
        return CODE_NO_NETWORK, {"error": str(e)}


def post(url, headers, payload=None, retry=False):
    """POST 默认不重试：抽奖/领奖等写操作若在服务端处理完成后才超时，重试会重复提交。"""
    return _request_with_retry(url, headers, method="POST", payload=payload, retry=retry)


def get(url, headers):
    return _request_with_retry(url, headers, method="GET", retry=True)


def _retry_delays(code):
    """该失败码对应的退避节奏；空元组表示"重试也没用"，立刻如实返回。

    只有这两类值得再试：本机网络没就绪（-1）、服务端抖动（5xx）。
    4xx 是业务规则或参数问题，重试一百次也是同一个答案；CODE_BUDGET_OUT 更是
    连请求都没发出去，再试只会离被强杀更近一步。
    """
    if code == CODE_NO_NETWORK:
        return NETWORK_RETRY_DELAYS
    if code >= 500:
        return SERVER_RETRY_DELAYS
    return ()


def _request_with_retry(url, headers, method="GET", payload=None, retry=True):
    """带时间预算的请求：失败按退避节奏重试，超时上限随剩余预算收缩，预算不足则直接放弃。

    返回 CODE_BUDGET_OUT 表示"没发出去，因为再发就要超出任务时限了"——调用方据此提前
    收尾，保证 emit 一定能执行到。

    退避节奏见 NETWORK_RETRY_DELAYS：早期版本固定"重试 1 次、隔 5 秒"，对最常见的
    失败场景（刚开机/唤醒，网络还要几十秒才就绪）几乎是无效重试。
    """
    if _budget_left() <= 1:
        return CODE_BUDGET_OUT, {"error": "已达本次运行时间预算，跳过剩余请求"}

    code, body = _request(url, headers, method=method, payload=payload,
                          timeout=max(1, min(REQUEST_TIMEOUT, _budget_left())))
    if not retry:
        return code, body

    # 退避进度按"失败类型"各记一份，而不是一个全局计数。
    # 失败类型会在重试途中变化：典型的是冷启动——前几次网络不可达（网卡刚连上），
    # 之后转成 500（代理还没就绪）。全局计数会让这种 5xx 撞上已经用光的计数、
    # 一次都重试不到（网络类已推进到 2，而 5xx 的节奏只有 2 项）。按节奏分桶后，
    # 每类各自从头走自己的退避表。总尝试次数仍有界：至多 len(两类节奏之和)+1 次。
    attempts = {}
    while True:
        delays = _retry_delays(code)
        if not delays:
            return code, body
        used = attempts.get(delays, 0)
        if used >= len(delays):
            return code, body
        delay = delays[used]
        attempts[delays] = used + 1
        # 一轮重试最坏要占掉 delay + 一整个超时，预算不够就别开始：宁可现在如实返回
        # 失败，也不能跑穿任务时限被系统强杀——那样连日志都写不出来，当天记录整条丢失。
        if _budget_left() <= delay + REQUEST_TIMEOUT:
            return code, body
        time.sleep(delay)
        code, body = _request(url, headers, method=method, payload=payload,
                              timeout=max(1, min(REQUEST_TIMEOUT, _budget_left())))


def _http_label(code):
    """把伪 HTTP 码翻译成人话；-1/-2 是脚本自定义的"没拿到响应"标记。"""
    if code == CODE_NO_NETWORK:
        return "网络不可达"
    if code == CODE_BUDGET_OUT:
        return "时间预算耗尽"
    return "HTTP %s" % code


def dig(obj, key):
    """在可能被 data/result 包裹的响应里找字段，兼容信封结构。"""
    if isinstance(obj, dict):
        if key in obj and obj[key] is not None:
            return obj[key]
        for k in ("data", "result", "resp", "response"):
            if k in obj and isinstance(obj[k], dict):
                r = dig(obj[k], key)
                if r is not None:
                    return r
    return None


def _api_success(code, body):
    """同时检查 HTTP 状态和 JSON 业务码，避免把业务失败当作状态转换成功。"""
    business_code = body.get("code") if isinstance(body, dict) else None
    return 200 <= code < 300 and (
        business_code is None or (type(business_code) is int and business_code == 0))


def _api_json_success(code, body):
    return isinstance(body, dict) and "raw" not in body and _api_success(code, body)


def fmt_credit(v):
    """积分显示用：能转 int 就转，否则原样返回（OverflowError 同理，见 as_int）。"""
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return v


def _json_default(value):
    """json.dumps 的兜底：非 JSON 类型一律转成字符串；str() 本身抛异常的对象也不放过。"""
    try:
        return str(value)
    except Exception:
        return "<%s 不可序列化>" % type(value).__name__


def _dumps(out):
    """序列化汇报内容；default 兜住意外混入的非 JSON 类型，绝不让唯一的输出通道崩掉。"""
    try:
        return json.dumps(out, ensure_ascii=False, default=_json_default)
    except Exception:
        try:
            return repr(out)
        except Exception:
            return "<汇报内容不可序列化>"


def _redact(text):
    for value in sorted(_sensitive_values, key=len, reverse=True):
        text = text.replace(value, "[REDACTED]")
        escaped = json.dumps(value, ensure_ascii=False)[1:-1]
        if escaped != value:
            text = text.replace(escaped, "[REDACTED]")
    return text


def emit(out, action):
    """每次运行都写日志文件：silent 类只写日志，其余命令先打印到 stdout、再追加到同一份日志；
    只有 help 不写。本函数保证不抛异常。

    判定用前缀而不是等号：boot_claim.py 以 silent-* 前缀调用（无窗口运行），此时
    sys.stdout 是 None，print 会静默成功（不抛异常），于是"打到 stdout"等于扔进黑洞——
    NO_AUTH、AUTH_REJECTED 这类最需要人处理的结果会一条不剩地消失。

    ERROR 两条通道都走：调用方若把命令名写错（silent-* 拼成 slient-*），action 不带
    silent 前缀，走 stdout 就等于扔进黑洞，无窗口运行下这次失败再没有任何痕迹——
    正是本脚本想杜绝的"当天日志整条丢失"。
    """
    if isinstance(out, dict):
        out = dict(out)
        out.setdefault("needs_attention", out.get("result") in (
            "ERROR", "UNKNOWN", "NETWORK", "TIMEOUT", "NO_AUTH", "NO_SESSION",
            "AUTH_ERROR", "AUTH_REJECTED", "FORBIDDEN", "DEFERRED", "SERVER_ERROR"))
        if out["needs_attention"]:
            out["update_hint"] = (
                "请按 report 中的原因处理：凭据类问题（AUTH_REJECTED / EXPIRED / MISSING）"
                "需在 WorkBuddy 桌面端重新登录后再运行；"
                "网络类问题稍后重新运行即可。完整对照表见 README.md 的「排错」一节。"
            )
    if _config_warning and isinstance(out, dict):
        out = dict(out, config_warning=_config_warning)
    if isinstance(out, dict) and not str(action).startswith("silent") and action != "help":
        # 每次运行都留痕：日志里用 command 标明是哪条命令产生的这一行
        out.setdefault("command", action)
    payload = _redact(_dumps(out))
    if not str(action).startswith("silent"):
        try:
            print(payload)
        except Exception:
            pass  # stdout 不可用（编码/管道问题）时不中断，结果仍会落到日志
        if action == "help":
            return  # 帮助文本不是运行结果，不写日志

    line = "[%s] %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), payload)
    default_log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "signin.log")
    # 自定义路径不可写时回退到脚本同目录，避免无窗口运行下结果彻底丢失
    for path in (os.environ.get("WORKBUDDY_SIGNIN_LOG") or default_log, default_log):
        try:
            with open(path, "a", encoding="utf-8") as lf:
                lf.write(line)
            return
        except Exception:
            continue


def _is_already_checked_in(code, body):
    """领取接口返回是否表示"今日已签"（兼容 2xx + null 与明确的已签到提示）。"""
    if body is None:
        return 200 <= code < 300
    if not (200 <= code < 300 or code == 400) or not isinstance(body, dict):
        return False
    msg = body.get("msg")
    return isinstance(msg, str) and re.match(
        r"^(?:您|你)?(?:今日|今天)?(?:已经|已)(?:签到(?:过)?|签过|打卡(?:过)?)(?:了)?(?:$|[。！!，,；;\s])",
        msg.strip(),
    ) is not None


def _is_claim_in_flight(code, body):
    """识别领取接口的固定处理中回执。"""
    if code != 429 or not isinstance(body, dict) or body.get("code") != 10001:
        return False
    msg = body.get("msg")
    return isinstance(msg, str) and msg.strip() in ("请求处理中", "请求处理中，请勿重复操作")


def _already_report(status, via=None):
    """根据状态构造"今日已签"汇报 dict。"""
    today_credit = dig(status, "today_credit") or dig(status, "daily_credit")
    streak_days = dig(status, "streak_days")
    total_credits = dig(status, "total_credits")
    is_streak_day = dig(status, "is_streak_day")
    next_streak_day = dig(status, "next_streak_day")
    inner = []
    if today_credit is not None:
        inner.append("今日 +%s" % fmt_credit(today_credit))
    if streak_days is not None:
        inner.append("连续 %s 天" % streak_days)
    if total_credits is not None:
        inner.append("累计 %s 积分" % fmt_credit(total_credits))
    prefix = via or "今日已签过"
    report = "%s（%s）" % (prefix, "，".join(inner)) if inner else prefix
    return {
        "result": "ALREADY",
        "report": report,
        "today_credit": today_credit,
        "streak_days": streak_days,
        "total_credits": total_credits,
        "is_streak_day": is_streak_day,
        "next_streak_day": next_streak_day,
    }


def _checkin_status_error(scode, sbody, *, recheck=False):
    step = "回查签到状态" if recheck else "查签到状态"
    if scode == CODE_BUDGET_OUT:
        report = ("领取请求已提交，预算不足以回查签到状态，下一轮确认结果"
                  if recheck else "已达本次运行时间预算，签到跳过，下次自动重试")
        return {"result": "TIMEOUT", "step": step, "http": scode, "report": report}
    if scode == CODE_NO_NETWORK:
        error = dig(sbody, "error")
        report = ("领取请求已提交，回查时网络不可达，下一轮确认结果"
                  if recheck else "网络不可达，签到跳过，下次自动重试")
        return {"result": "NETWORK", "step": step, "http": scode, "error": error,
                "report": "%s（%s）" % (report, error or "")}
    if scode in (401, 403):
        return _auth_failure(scode, step)
    if scode >= 500:
        return {"result": "SERVER_ERROR", "step": step, "http": scode, "status_body": sbody,
                "report": "签到状态查询失败（%s）" % (dig(sbody, "msg") or _http_label(scode))}
    if not _api_success(scode, sbody):
        detail = dig(sbody, "msg") or _http_label(scode)
        return {"result": "ERROR", "step": step, "http": scode, "status_body": sbody,
                "report": "签到状态查询失败（%s）" % detail}
    return None


def _recheck_claim(headers, endpoint):
    """等进行中的领取落库，按回查结果汇报。"""
    scode, status = CODE_BUDGET_OUT, {}
    # 请求层要求至少留出 1 秒预算才会发出回查。
    if _budget_left() > CLAIM_IN_FLIGHT_WAIT + 1:
        time.sleep(CLAIM_IN_FLIGHT_WAIT)
        scode, status = post(endpoint + "/v2/billing/meter/checkin-activity-status",
                             headers, retry=True)
    error = _checkin_status_error(scode, status, recheck=True)
    if error:
        return 1, error

    checked_in = dig(status, "today_checked_in")
    if checked_in in (True, 1):
        return 0, _already_report(status, via="今日已签过（服务端已处理同一笔领取）")
    if checked_in in (False, 0):
        # 回查时仍未签到 = 这一轮没能确认领取成功，必须按"未完成"汇报（退出码 1），
        # 否则 boot_claim 会把 429 当成签到完成写进日志
        return 1, {
            "result": "DEFERRED",
            "report": "服务端正在处理同一笔领取，回查时仍未签到，留到下一轮确认",
        }
    return 1, {"result": "UNKNOWN", "step": "回查签到状态", "http": scode, "status_body": status,
               "report": "回查签到状态缺失或无法识别，等待下一轮确认"}


def _claim_failure_label(code):
    """领取失败时的结果标签：网络/预算/服务端/业务错误分开，boot_claim 据此决定是否换凭据。"""
    if code == CODE_NO_NETWORK:
        return "NETWORK"
    if code == CODE_BUDGET_OUT:
        return "TIMEOUT"
    if code >= 500:
        return "SERVER_ERROR"
    return "ERROR"


def _claim_failure_report(code, body):
    if code == CODE_NO_NETWORK:
        return "网络不可达，领取未完成，下次自动重试（%s）" % (dig(body, "error") or "未知错误")
    if code == CODE_BUDGET_OUT:
        return "已达本次运行时间预算，领取未完成，下次自动重试"
    return "领取失败（%s）" % (dig(body, "msg") or _http_label(code))


def _recheck_summary(recheck):
    """把回查结果折叠进领取结果：已签→ALREADY，未签→DEFERRED，回查本身失败→按失败汇报。"""
    if not isinstance(recheck, dict):
        return {"result": "ERROR", "report": "回查签到状态失败（无法识别的回查结果）"}
    result = recheck.get("result")
    if result in ("ALREADY", "DEFERRED"):
        return {"result": result, "report": recheck.get("report")}
    detail = recheck.get("report") or result or "未知错误"
    return {"result": result or "ERROR",
            "report": "领取请求已受理，但回查签到状态失败，本轮未确认：%s" % detail}


KNOWN_ACTIONS = ("status", "claim", "all", "doctor", "help")

# ---- 已停用的命令 ----
# 本项目只做「开机自启 → 读当前登录凭据 → 领取一次 → 退出」这一条链路（boot_claim.py）。
# 下面这些命令名仍然被认识，但一律拒绝执行、不发任何请求。
REMOVED_ACTIONS = ("auto", "silent", "growth", "silent-poll", "silent-growth",
                   "auto-all", "silent-all")
REMOVED_NOTICE = (
    "auto / growth / 轮询命令已停用：本项目不定时签到，也不调用成长中心"
    "（礼物、任务、盲盒、兑换、抽奖、补登）。开机自启的一次性领取用 boot_claim.py；"
    "手工调试可用 claim / status / doctor。"
)
# 账号绑定已移除：脚本只领桌面端当前登录的账号，不需要绑定，也没有账号清单。
REMOVED_ACCOUNT_ACTIONS = ("accounts", "bind", "use", "unbind")
ACCOUNT_REMOVED_NOTICE = (
    "账号绑定功能已移除：脚本只领 WorkBuddy 桌面端当前登录的账号，没有账号清单，"
    "所以不需要 bind / use / unbind / accounts。换账号后在客户端登录新账号即可，"
    "下次运行自动跟随。"
)


def _help_output():
    return {"result": "HELP", "usage": [
        "boot_claim.py            # 开机自启的一次性领取：国内版 / 国际版（WorkBuddy AI）客户端"
        "当前登录的账号各领一次，完成后退出",
        "signin.py status|claim|all   # 单份凭据（最近写入的，或 WORKBUDDY_AUTH_FILE 指定的）",
        "signin.py doctor",
    ], "report": "本项目不含定时任务与 auto/成长中心流程；"
                 "领取由 boot_claim.py 在开机时执行一次，桌面端每个版本客户端"
                 "（国内版 / 国际版 WorkBuddy AI）当前登录的账号各领一次，"
                 "签到完成或今日已领取后自行退出"}


def _parse_argv(argv):
    """把命令行拆成 action。参数出错抛 ValueError，由 main() 统一变成一条 ERROR 汇报。

    脚本只认桌面端当前登录的账号，所以没有 --account / --from / --force 这些选择器；
    旧用法仍会被识别并给出明确说明，而不是当成"未知参数"。
    """
    args = list(argv)
    positional = []
    for arg in args:
        if arg in ("-h", "--help", "help"):
            return "help"
        if arg in ("--account", "-a") or arg.startswith("--account="):
            raise ValueError("--account 已移除：脚本只领桌面端当前登录的账号，不需要指定账号")
        if arg in ("--from", "-f") or arg.startswith("--from="):
            raise ValueError("--from 已移除：账号绑定功能已取消")
        if arg == "--force":
            raise ValueError("--force 已移除：账号绑定功能已取消")
        if arg.startswith("-"):
            raise ValueError("未知参数：%s" % arg)
        positional.append(arg)
    if len(positional) > 1 and positional[0] not in REMOVED_ACTIONS \
            and positional[0] not in REMOVED_ACCOUNT_ACTIONS:
        raise ValueError("参数过多：%s（每条命令不接受参数）" % " ".join(positional[1:]))
    return positional[0] if positional else "help"


def main(argv=None):
    """薄壳：只负责取命令 + 兜住一切异常，保证结果必定落盘。"""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        action = _parse_argv(args)
    except ValueError as e:
        emit({"result": "ERROR", "report": "命令行参数无效：%s" % e, "needs_attention": True},
             args[0] if args else "claim")
        return 2
    try:
        return _run(action)
    except AuthError as e:
        emit(e.output(), action)
        return 1
    except Exception as e:
        # 无窗口运行下任何未捕获异常都会让当天的失败无痕消失，这里是最后一道防线
        emit({"result": "ERROR", "report": "脚本运行异常（%s）" % type(e).__name__,
              "needs_attention": True}, action)
        return 2


def _dispatch(action, headers, endpoint):
    """执行单账号动作，返回 (code, out, quiet, steps)。steps 只有调试命令会用到。"""
    # 以下为交互式调试命令，输出原始返回。走 emit 而非 print，这样非法配置的
    # config_warning 同样能带出来（这些命令不会是 silent，仍然打到 stdout）
    steps = []
    if action in ("status", "all"):
        scode, sbody = post(endpoint + "/v2/billing/meter/checkin-activity-status",
                            headers, retry=True)
        ok = _api_json_success(scode, sbody)
        if ok:
            out = {"step": "status", "http": scode, "body": sbody, "needs_attention": False}
        else:
            # 失败时带 result 标签（AUTH_REJECTED / NETWORK / TIMEOUT / ERROR …），
            # 调用方只看 result 就能分流，不必自己解析 http 码
            out = dict(_checkin_status_error(scode, sbody),
                       step="status", http=scode, body=sbody, needs_attention=True)
        steps.append(out)
        if not ok:
            return 1, out, False, steps

    if action in ("claim", "all"):
        ccode, cbody = post(endpoint + "/v2/billing/meter/daily-checkin", headers, retry=True)
        if ccode in (401, 403):
            out = dict(_auth_failure(ccode, step="claim"), body=cbody)
            steps.append(out)
            return 1, out, False, steps
        out = {"step": "claim", "http": ccode, "body": cbody}
        if _is_claim_in_flight(ccode, cbody):
            code, out["recheck"] = _recheck_claim(headers, endpoint)
            out.update(_recheck_summary(out["recheck"]))
        else:
            already = _is_already_checked_in(ccode, cbody)
            if already or _api_json_success(ccode, cbody):
                out["result"] = "ALREADY" if already else "CLAIMED"
                code = 0
            else:
                out["result"] = _claim_failure_label(ccode)
                out["report"] = _claim_failure_report(ccode, cbody)
                code = 1
        out["needs_attention"] = code != 0
        steps.append(out)
        return code, out, False, steps

    return 0, {"result": "OK"}, False, steps


def _run_one_account(action, auth_file):
    """跑一个凭据；返回 (code, out, quiet, steps)，所有异常都转成可汇报结果。"""
    if auth_file is None:
        return 1, {"result": "MISSING", "needs_attention": True,
                   "report": "找不到桌面端的登录凭据，请先在 WorkBuddy 桌面端登录"}, False, []

    try:
        session = load_session_retry(auth_file)
    except json.JSONDecodeError as e:
        # JSONDecodeError 是 ValueError 的子类，必须先于下面的分支捕获，否则会被误归类
        return 2, {"result": "ERROR", "needs_attention": True,
                   "report": "登录凭据文件不是合法 JSON（%s），请重新登录 WorkBuddy 桌面端" % e}, False, []
    except ValueError as e:
        # 文件编码损坏（UnicodeDecodeError 也是 ValueError 子类）等情形
        return 2, {"result": "ERROR", "needs_attention": True,
                   "report": "登录凭据文件内容损坏（%s: %s），请重新登录 WorkBuddy 桌面端"
                             % (type(e).__name__, e)}, False, []
    except Exception as e:
        # 无读取权限等其它 IO 问题
        return 2, {"result": "ERROR", "needs_attention": True,
                   "report": "读取登录凭据失败（%s: %s），请重新登录 WorkBuddy 桌面端"
                             % (type(e).__name__, e)}, False, []

    try:
        _validate_session(session)
        if action == "doctor":
            return 0, run_doctor(session), False, []
        session = resolve_session(session)
        headers = build_headers(session)
    except AuthError as e:
        return 1, e.output(), False, []

    endpoint = session_endpoint(session)
    out_entry = {"uid_hint": _uid_hint(session["account"].get("uid"))}
    code, out, quiet, steps = _dispatch(action, headers, endpoint)
    out = dict(out_entry, **out) if isinstance(out, dict) else out
    return code, out, quiet, steps


def _run(action):
    _start_budget()
    if action in REMOVED_ACTIONS:
        # 先于 KNOWN_ACTIONS 判断：这些命令名仍然被认识，但已停用。
        emit({"result": "REMOVED", "command": action, "report": REMOVED_NOTICE,
              "needs_attention": True}, "removed")
        return 2
    if action in REMOVED_ACCOUNT_ACTIONS:
        emit({"result": "REMOVED", "command": action, "report": ACCOUNT_REMOVED_NOTICE,
              "needs_attention": True}, "removed")
        return 2
    if action not in KNOWN_ACTIONS:
        emit({"result": "ERROR",
              "report": "未知命令：%s（可用：%s）" % (action, " / ".join(KNOWN_ACTIONS))},
             action)
        return 2
    if action == "help":
        emit(_help_output(), action)
        return 0
    return _run_current(action)


def _run_current(action):
    """读桌面端当前登录的凭据跑一次命令；结果写日志。"""
    try:
        path, looked = find_auth_file()
    except Exception as e:
        emit({"result": "ERROR", "report": "读取登录凭据失败（%s）" % type(e).__name__,
              "needs_attention": True}, action)
        return 2
    if not path:
        emit({"result": "NO_ACCOUNTS", "needs_attention": True, "looked_in": looked,
              "report": "未找到 WorkBuddy 桌面端的登录凭据（已检查 %d 个位置）：请先在桌面端登录后再运行"
                        "（或用 WORKBUDDY_AUTH_FILE 指定凭据文件）" % len(looked)}, action)
        return 1

    code, out, quiet, steps = _run_one_account(action, path)
    # 最后一步就是最终结果本身：中间步骤各写一行，最终结果只写一次，避免日志里重复
    for step in steps[:-1]:
        emit(step, action)
    emit(out, action)
    return code


if __name__ == "__main__":
    sys.exit(main())
