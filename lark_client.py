import json
import os
import subprocess
from pathlib import Path


BASE_DIR = Path(__file__).parent.resolve()
NPM_BIN = Path(r"C:\Users\Administrator\AppData\Local\npm-cache\_npx\8f08eae71a6e4041\node_modules\.bin")
JQ_BIN = Path(r"C:\Users\Administrator\AppData\Local\Microsoft\WinGet\Packages\jqlang.jq_Microsoft.Winget.Source_8wekyb3d8bbwe")

_BASE_ENV = None


def build_env():
    global _BASE_ENV
    if _BASE_ENV is not None:
        return _BASE_ENV
    env = os.environ.copy()
    env["PATH"] = f"{NPM_BIN};{JQ_BIN};" + env.get("PATH", "")
    _BASE_ENV = env
    return _BASE_ENV


def parse_out(proc):
    out = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
    err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
    if out:
        try:
            return json.loads(out)
        except Exception:
            pass
    return {"code": -1, "msg": out + err}


def parse_raw(stdout, stderr):
    out = stdout.decode("utf-8", errors="replace").strip()
    err = stderr.decode("utf-8", errors="replace").strip()
    if out:
        try:
            return json.loads(out)
        except Exception:
            pass
    return {"code": -1, "msg": out + err}


def run_lark(method, path, *, data=None, params=None, timeout=15):
    json_bytes = None
    if data is not None:
        json_bytes = json.dumps(data, ensure_ascii=False).encode("utf-8")
    elif params is not None:
        json_bytes = json.dumps(params, ensure_ascii=False).encode("utf-8")

    if json_bytes is None:
        proc = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-Command", f"& lark-cli api {method} {path}"],
            capture_output=True,
            env=build_env(),
            cwd=str(BASE_DIR),
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return parse_out(proc)

    proc = subprocess.Popen(
        ["powershell", "-ExecutionPolicy", "Bypass", "-Command", f"& lark-cli api {method} {path} --params -"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=build_env(),
        cwd=str(BASE_DIR),
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        stdout, stderr = proc.communicate(input=json_bytes, timeout=timeout)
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
