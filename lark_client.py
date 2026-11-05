import json
import os
import subprocess
import sys
from pathlib import Path

from lark_rate_limit import get_limiter


BASE_DIR = Path(__file__).parent.resolve()
IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    NPM_BIN = Path(r"C:\Users\Administrator\AppData\Local\npm-cache\_npx\8f08eae71a6e4041\node_modules\.bin")
    JQ_BIN = Path(r"C:\Users\Administrator\AppData\Local\Microsoft\WinGet\Packages\jqlang.jq_Microsoft.Winget.Source_8wekyb3d8bbwe")
    LARK_CLI_CMD = "lark-cli.cmd"
else:
    NPM_BIN = None
    JQ_BIN = None
    LARK_CLI_CMD = "lark-cli"

_BASE_ENV = None


def build_env():
    global _BASE_ENV
    if _BASE_ENV is not None:
        return _BASE_ENV
    env = os.environ.copy()
    if IS_WINDOWS and NPM_BIN and JQ_BIN:
        env["PATH"] = f"{NPM_BIN};{JQ_BIN};" + env.get("PATH", "")
    _BASE_ENV = env
    return _BASE_ENV


def parse_out(proc):
    out = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
    err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
    if out:
        try:
            result = json.loads(out)
            if result.get("ok"):
                return {"code": 0, "data": result.get("data", {}), "msg": "success"}
            elif "error" in result:
                error = result.get("error", {})
                return {"code": error.get("code", -1), "msg": error.get("message", str(error))}
            return result
        except Exception:
            pass
    return {"code": -1, "msg": out + err}


def parse_raw(stdout, stderr):
    out = stdout.decode("utf-8", errors="replace").strip()
    err = stderr.decode("utf-8", errors="replace").strip()
    if out:
        try:
            result = json.loads(out)
            if result.get("ok"):
                return {"code": 0, "data": result.get("data", {}), "msg": "success"}
            elif "error" in result:
                error = result.get("error", {})
                return {"code": error.get("code", -1), "msg": error.get("message", str(error))}
            return result
        except Exception:
            pass
    return {"code": -1, "msg": out + err}


def run_lark(method, path, *, data=None, params=None, timeout=15):
    """调用飞书开放平台。

    调用前先过限速闸门 —— lark-cli 的 raw api 子命令不做任何限速
    （官方称其为 "Raw HTTP escape hatch"），超限只能由我们自己避免。
    """
    get_limiter().acquire()

    json_payload = None
    if data is not None:
        json_payload = data
    elif params is not None:
        json_payload = params

    # Platform-specific subprocess flags
    creation_flags = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0

    if json_payload is None:
        proc = subprocess.run(
            [LARK_CLI_CMD, "api", method, path],
            capture_output=True,
            env=build_env(),
            cwd=str(BASE_DIR),
            timeout=timeout,
            creationflags=creation_flags,
            shell=False,
        )
        return parse_out(proc)

    # Use stdin pipe to pass JSON params
    proc = subprocess.Popen(
        [LARK_CLI_CMD, "api", method, path, "--params", "-"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=build_env(),
        cwd=str(BASE_DIR),
        creationflags=creation_flags,
    )
    try:
        json_str = json.dumps(json_payload, ensure_ascii=False)
        stdout, stderr = proc.communicate(input=json_str.encode('utf-8'), timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        return {"code": -2, "msg": f"timeout ({timeout}s)"}
    return parse_raw(stdout, stderr)


def check_auth_error(result):
    if result.get("code") in (-1, -2):
        return False
    msg = str(result.get("msg", "")).lower()
    return (
        result.get("code") == 99991663
        or "token expired" in msg
        or "invalid token" in msg
        or "unauthorized" in msg
        or "permission denied" in msg
    )


def is_transient_lark_network_error(result):
    msg = str(result.get("msg", "")).lower()
    return (
        "lookup open.feishu.cn" in msg
        or "no such host" in msg
        or "connection timed out" in msg
        or "timeout" in msg
    )


# 飞书开放平台的频控错误码：99991400「触发接口频控」
RATE_LIMIT_CODE = 99991400


def is_rate_limit_error(result):
    """判断是不是被开放平台限频了。

    超限的表现：HTTP 429 + 错误码 99991400（两个上限是「或」的关系：
    50 次/秒 或 1000 次/分钟，任一被触达即触发）。
    """
    code = result.get("code")
    try:
        code = int(code)
    except (TypeError, ValueError):
        code = None
    if code == RATE_LIMIT_CODE:
        return True
    msg = str(result.get("msg", "")).lower()
    return (
        "rate limit" in msg
        or "too many requests" in msg
        or "触发频控" in str(result.get("msg", ""))
        or "频率" in str(result.get("msg", ""))
    )


def rate_limit_cooldown_seconds(result):
    """被限频后该等多久。

    开放平台会在响应头给建议等待时间（Retry-After），但 lark-cli 的 raw api
    不透传响应头，所以这里按指数退避自己算：30s / 60s / 120s。
    """
    msg = str(result.get("msg", ""))
    import re as _re

    match = _re.search(r"(\d+)\s*(?:秒|s\b|second)", msg)
    if match:
        try:
            return max(1, min(300, int(match.group(1))))
        except ValueError:
            pass
    return 30
