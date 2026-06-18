#!/usr/bin/env python3
"""Feishu webhook card delivery helpers."""

import json
import time

import requests


MAX_MSG_LENGTH = 30000
WEBHOOK_WHITELIST = ("复盘哥", "私募机构圈")

_HTTP = requests.Session()
_HTTP.mount("http://", requests.adapters.HTTPAdapter(pool_connections=10, pool_maxsize=30))
_HTTP.mount("https://", requests.adapters.HTTPAdapter(pool_connections=10, pool_maxsize=30))


def webhook_allowed(group_name):
    gn = group_name or ""
    return any(w in gn for w in WEBHOOK_WHITELIST)


def send_card_with_context(
    text,
    time_str,
    webhooks,
    tid,
    group_name,
    header_label=None,
    skip_time_head=False,
    _retry=2,
):
    """Send an interactive card to webhooks; returns True only if all sends succeed."""
    n = max(1, (len(text) + MAX_MSG_LENGTH - 1) // MAX_MSG_LENGTH)
    all_ok = True
    for i in range(n):
        seg = text[i * MAX_MSG_LENGTH:(i + 1) * MAX_MSG_LENGTH]
        header = None if skip_time_head else ("\u23f0 " + time_str)
        if header_label:
            header = (
                "\u3010" + header_label + "\u3011\n"
                + ("\u23f0 " if not skip_time_head else "")
                + time_str
            ) if not skip_time_head else ("\u3010" + header_label + "\u3011")
        card_content = (header + "\n" + seg) if header else seg
        card = {
            "config": {"wide_screen_mode": True},
            "elements": [
                {"tag": "div", "text": {"content": card_content, "tag": "lark_md"}}
            ],
        }
        payload = json.dumps({"msg_type": "interactive", "card": card})
        for wh in webhooks:
            last_err = None
            for attempt in range(_retry + 1):
                try:
                    r = _HTTP.post(
                        wh,
                        data=payload.encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        timeout=10,
                    )
                    resp = r.json()
                    if resp.get("code") == 0 or resp.get("statusCode") == 0:
                        last_err = None
                        break
                    last_err = resp
                except Exception as e:
                    last_err = {"code": -1, "msg": str(e)}
                if last_err and attempt < _retry:
                    time.sleep(2)
                    continue
                if attempt < _retry:
                    time.sleep(1)
            if last_err is not None:
                all_ok = False
                print(f"[{tid}] Webhook err -> {wh[:60]}... after {_retry + 1} attempts: {str(last_err)[:120]}")
        if n > 1:
            time.sleep(1)
    return all_ok


def send_card(text, time_str, webhooks):
    return send_card_with_context(text, time_str, webhooks, "?", "?")
