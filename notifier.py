#!/usr/bin/env python3
"""Personal Feishu notification helpers."""

import json
import subprocess
import sys
import uuid

from lark_client import build_env

IS_WINDOWS = sys.platform == "win32"


def send_notify(base_dir, text, notify_ids=None):
    ids = notify_ids or []
    if not ids:
        return
    for uid in ids:
        _send_notify_one(base_dir, text, uid)


def _receive_id_type(uid):
    """根据 ID 前缀判断 receive_id_type：oc_ 开头是用户 open_id，其余按 chat_id 处理。"""
    if str(uid).startswith("oc_"):
        return "open_id"
    return "chat_id"


def _send_notify_one(base_dir, text, uid):
    data = json.dumps({
        "receive_id": uid,
        "msg_type": "text",
        "content": json.dumps({"text": text}, ensure_ascii=False),
    }, ensure_ascii=False)
    uid_hex = uuid.uuid4().hex
    data_file = base_dir / f"_notify_data_{uid_hex}.json"
    params_file = base_dir / f"_notify_params_{uid_hex}.json"
    id_type = _receive_id_type(uid)
    try:
        with open(data_file, "w", encoding="utf-8") as f:
            json.dump(json.loads(data), f, ensure_ascii=False)
        with open(params_file, "w", encoding="utf-8") as f:
            json.dump({"receive_id_type": id_type}, f)
        env = build_env()

        if IS_WINDOWS:
            result = subprocess.run(
                [
                    "powershell",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    f"& lark-cli api post /open-apis/im/v1/messages --params '@{params_file}' --data '@{data_file}'",
                ],
                capture_output=True,
                env=env,
                cwd=str(base_dir),
                timeout=15,
            )
        else:
            result = subprocess.run(
                [
                    "lark-cli", "api", "post", "/open-apis/im/v1/messages",
                    "--params", f"@{params_file}",
                    "--data", f"@{data_file}",
                ],
                capture_output=True,
                env=env,
                cwd=str(base_dir),
                timeout=15,
            )
        r = result.stdout.decode("utf-8", errors="replace").strip()
        err = result.stderr.decode("utf-8", errors="replace").strip()
        if r:
            try:
                payload = json.loads(r)
                if payload.get("code") == 0:
                    print(f"[Notify] Sent to {uid[:20]}... ({id_type}): {text[:60]}")
                    return
                print(f"[Notify] Failed to {uid[:20]}...: code={payload.get('code')} msg={payload.get('msg', '')[:200]}")
                return
            except (ValueError, TypeError):
                pass
        hint = []
        if err:
            hint.append(f"stderr={err[:200]}")
        if result.returncode != 0:
            hint.append(f"returncode={result.returncode}")
        if not hint:
            hint.append("(no stdout, no stderr, returncode=0 -- lark-cli may be silent)")
        print(f"[Notify] Failed to {uid[:20]}...: {' | '.join(hint)}")
    except subprocess.TimeoutExpired:
        print(f"[Notify] Failed to {uid[:20]}...: TIMEOUT > 15s (lark-cli hung)")
    except Exception as e:
        print(f"[Notify] Exception to {uid[:20]}...: {e}")
    finally:
        if data_file.exists():
            data_file.unlink()
        if params_file.exists():
            params_file.unlink()
