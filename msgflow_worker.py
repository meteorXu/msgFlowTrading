#!/usr/bin/env python3
"""
msgflow_worker.py - 用 PowerShell 管道传参给 lark-cli,解析 Feishu post 富文本
"""
import subprocess
import json
import os
import sys
import time
import base64
import re
import requests
import concurrent.futures
import traceback
import datetime
from pathlib import Path
from contextlib import contextmanager

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
sys.stderr.reconfigure(encoding='utf-8', errors='replace')

BASE_DIR = Path(__file__).parent.resolve()
CONFIG_FILE = BASE_DIR / "sync_config.json"
STATE_DIR = BASE_DIR / "tmp_state"
OCR_SCRIPT = BASE_DIR / "ocr_engine.py"

NPM_BIN = Path(r"C:\Users\Administrator\AppData\Local\npm-cache\_npx\8f08eae71a6e4041\node_modules\.bin")
JQ_BIN = Path(r"C:\Users\Administrator\AppData\Local\Microsoft\WinGet\Packages\jqlang.jq_Microsoft.Winget.Source_8wekyb3d8bbwe")
MAX_MSG_LENGTH = 30000
USER_NOTIFY_ID = None  # 启动时从配置文件加载

STATE_DIR.mkdir(exist_ok=True)

_HTTP = requests.Session()
_HTTP.mount("http://", requests.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=50))
_HTTP.mount("https://", requests.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=50))
_BASE_ENV = None
_OCR_NOISE_RE = re.compile(r"图片中没有文字|该图片中没有文字")
_SHORT_LINK_RE = re.compile(
    r"https?://(?:curl\.so|t\.co|bit\.ly|tinyurl\.com|goo\.gl)/[^\s]*"
)
_PHONE_RE = re.compile(r"\b1[3-9]\d{9}\b")
_EXTRACT_URL_RE = re.compile(r"https?://[^\s\)\]\"'>]+")
_PARAGRAPH_SPLIT_RE = re.compile(r"\n\s*\n+")
_QUOTE_SEPARATOR_RE = re.compile(r"(\n|\r\n|\r)\s*-{3,}\s*(\n|\r\n|\r)")
_TIME_HEAD_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[^\d]\d{2}:\d{2}(?::\d{2})?\b")


@contextmanager
def _chat_file_lock(chat_id):
    """Best-effort cross-process lock for per-chat cursor/url state."""
    lock_path = STATE_DIR / f"{chat_id}.lock"
    lock_file = open(lock_path, "a+", encoding="utf-8")
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        acquired = True
        yield True
    except OSError:
        yield False
    finally:
        if acquired:
            try:
                if os.name == "nt":
                    import msvcrt
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
        lock_file.close()


def _ingest_to_msgflowweb(channel_uuid, messages, cfg):
    """将消息 POST 到 msgflowweb /api/ingest"""
    cfg = cfg or {}
    url = cfg.get("msgflowweb_ingest_url")
    token = cfg.get("msgflowweb_ingest_token")
    if not url or not token:
        print("[INGEST] skipped: msgflowweb_ingest_url/token not configured")
        return True
    link_payload_count = 0
    for msg in messages:
        links = msg.get("links")
        if not links:
            continue
        try:
            parsed = json.loads(links) if isinstance(links, str) else links
            link_payload_count += len(parsed) if isinstance(parsed, list) else 1
        except Exception:
            link_payload_count += 1
    print(f"[INGEST] posting channel={channel_uuid} messages={len(messages)} links={link_payload_count}")
    try:
        resp = _HTTP.post(url, json={
            "channelId": channel_uuid,
            "messages": messages,
        }, headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            print(f"[INGEST] -> msgflowweb {data.get('newCount', 0)} new, {data.get('skipCount', 0)} skip")
            return True
        else:
            print(f"[INGEST] msgflowweb error {resp.status_code}: {resp.text[:100]}")
    except Exception as e:
        print(f"[INGEST] failed: {e}")
    return False


def _flush_ingest_queue(channel_uuid, ingest_queue, cfg):
    if not channel_uuid or not ingest_queue:
        return True
    pending = list(ingest_queue)
    ok = _ingest_to_msgflowweb(channel_uuid, pending, cfg)
    if ok:
        del ingest_queue[:len(pending)]
    else:
        print(f"[INGEST] keeping {len(ingest_queue)} queued message(s) for final retry")
    return ok


def send_notify(text, notify_ids=None):
    """发送错误/失败通知到个人飞书账号(支持多 ID)"""
    ids = notify_ids or []
    if not ids:
        return
    for uid in ids:
        _send_notify_one(text, uid)

def _send_notify_one(text, uid):
    """发送给单个 user_id"""
    import uuid
    data = json.dumps({
        "receive_id": uid,
        "msg_type": "text",
        "content": json.dumps({"text": text}, ensure_ascii=False)
    }, ensure_ascii=False)
    tmp_dir = BASE_DIR
    uid_hex = uuid.uuid4().hex
    data_file = tmp_dir / f"_notify_data_{uid_hex}.json"
    params_file = tmp_dir / f"_notify_params_{uid_hex}.json"
    try:
        with open(data_file, "w", encoding="utf-8") as f:
            json.dump(json.loads(data), f, ensure_ascii=False)
        with open(params_file, "w", encoding="utf-8") as f:
            json.dump({"receive_id_type": "chat_id"}, f)
        env = build_env()
        result = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-Command",
             f"& lark-cli api post /open-apis/im/v1/messages --params '@{params_file}' --data '@{data_file}'"],
            capture_output=True, env=env, cwd=str(tmp_dir), timeout=15
        )
        r = result.stdout.decode("utf-8", errors="replace").strip()
        if r and json.loads(r).get("code") == 0:
            print(f"[Notify] Sent to {uid[:20]}...: {text[:60]}")
        else:
            print(f"[Notify] Failed to {uid[:20]}...: {r[:200]}")
    except Exception as e:
        print(f"[Notify] Exception to {uid[:20]}...: {e}")
    finally:
        if data_file.exists(): data_file.unlink()
        if params_file.exists(): params_file.unlink()


def run_lark(method, path, *, data=None, params=None, timeout=15):
    json_bytes = None
    if data is not None:
        json_bytes = json.dumps(data, ensure_ascii=False).encode('utf-8')
    elif params is not None:
        json_bytes = json.dumps(params, ensure_ascii=False).encode('utf-8')

    if json_bytes is None:
        proc = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-Command", f"& lark-cli api {method} {path}"],
            capture_output=True, env=build_env(), cwd=str(BASE_DIR), timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        return parse_out(proc)

    cmd = f"& lark-cli api {method} {path} --params -"
    proc = subprocess.Popen(
        ["powershell", "-ExecutionPolicy", "Bypass", "-Command", cmd],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=build_env(), cwd=str(BASE_DIR),
        creationflags=subprocess.CREATE_NO_WINDOW
    )
    try:
        stdout, stderr = proc.communicate(input=json_bytes, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        return {"code": -2, "msg": f"timeout ({timeout}s)"}
    return parse_raw(stdout, stderr)


def build_env():
    global _BASE_ENV
    if _BASE_ENV is not None:
        return _BASE_ENV
    e = os.environ.copy()
    e["PATH"] = f"{NPM_BIN};{JQ_BIN};" + e.get("PATH", "")
    _BASE_ENV = e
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


def _check_auth_error(result):
    """检测 Lark API auth 过期错误,返回 True 表示需要重新登录"""
    if result.get("code") in (-1, -2):
        return False
    msg = result.get("msg", "")
    if result.get("code") == 99991663:
        return True
    if "token expired" in msg.lower() or "invalid token" in msg.lower():
        return True
    if "unauthorized" in msg.lower() or "permission denied" in msg.lower():
        return True
    return False


def _send_card(text, time_str, webhooks, tid, group_name, header_label=None, skip_time_head=False, _retry=2):
    """Send card to webhook, returns True if all succeeded.
    header_label: source group name for multi-chat_id scenarios.
    skip_time_head: if True, do not prepend the time head (message already has it)."""
    n = max(1, (len(text) + MAX_MSG_LENGTH - 1) // MAX_MSG_LENGTH)
    all_ok = True
    for i in range(n):
        seg = text[i*MAX_MSG_LENGTH:(i+1)*MAX_MSG_LENGTH]
        header = None if skip_time_head else ("\u23f0 " + time_str)
        if header_label:
            header = ("\u3010" + header_label + "\u3011\n" + ("\u23f0 " if not skip_time_head else "") + time_str) if not skip_time_head else ("\u3010" + header_label + "\u3011")
        card_content = (header + "\n" + seg) if header else seg
        card = {
            "config": {"wide_screen_mode": True},
            "elements": [
                {"tag": "div", "text": {"content": card_content, "tag": "lark_md"}}
            ]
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
                # Feishu rate limit (code=43001) or 5xx: retry after backoff
                if last_err and attempt < _retry:
                    time.sleep(2)
                    continue
                if attempt < _retry:
                    time.sleep(1)
            if last_err is not None:
                all_ok = False
                print(f"[{tid}] Webhook err -> {wh[:60]}... after {_retry+1} attempts: {str(last_err)[:120]}")
        if n > 1:
            time.sleep(1)
    return all_ok



def send_card(text, time_str, webhooks):
    """兼容旧接口的 wrapper"""
    return _send_card(text, time_str, webhooks, "?", "?")


def _is_regex(s):
    """判断关键词是否为正则表达式(以明显正则特征开头)"""
    return s[0:1] in ('^', '(', '[') or s.startswith(('\\d', '\\w', '\\s', '\\b'))

def clean_text(content, kws=None, url_patterns=None, url_pattern_res=None):
    """过滤关键词、URL、OCR 失效提示和手机号,返回干净文本"""
    # OCR 失效通用提示(正则)
    content = _OCR_NOISE_RE.sub("", content)

    # 关键词过滤(支持正则,检测开头特征)
    if kws:
        for k in kws:
            if _is_regex(k):
                content = re.sub(k, "", content)
            else:
                content = content.replace(k, "")

    # URL 过滤(过滤黑名单域名)
    if url_pattern_res:
        for url_re in url_pattern_res:
            content = url_re.sub("", content)
    elif url_patterns:
        for pat in url_patterns:
            content = re.sub(r"https?://" + re.escape(pat) + r"[^\s]*", "", content)

    # 过滤短链接(curl 等短链服务)
    content = _SHORT_LINK_RE.sub("", content)

    # 手机号脱敏(1xx 开头,11位数字)
    content = _PHONE_RE.sub('****_mask****', content)

    return content.strip()


# ============================================================
# 链接抓取引擎(支持有道云笔记、docx)
# ============================================================
def split_paragraphs(text):
    """按空行切分文本,返回段落列表(去除空段落)。
    飞书回复引用分隔符（--- 行）不单独成段，而是合并到前一段。"""
    # 先将回复引用分隔符行（---）及其前后的段落级换行合并为普通空格，
    # 防止 --- 行被误判为独立段落。
    # 匹配: (换行)(零或多空白+至少3个-)(换行) → 替换为 " \2"（分隔符内容保留，但前后换行变空格）
    text = _QUOTE_SEPARATOR_RE.sub(r' \2', text)
    # 再按段落级空行切分
    parts = _PARAGRAPH_SPLIT_RE.split(text)
    return [p.strip() for p in parts if p.strip()]


def fetch_youdao_note(url):
    """抓取有道云笔记分享页面正文,按空行分段返回
    超时或失败时返回原文链接(保留链接文本,不丢失)。"""
    import requests as _req
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "text/html,application/xhtml+xml",
    }
    try:
        r = _HTTP.get(url, headers=headers, timeout=(10, 20), allow_redirects=True)
        r.raise_for_status()
        r.encoding = r.apparent_encoding or 'utf-8'
    except _req.exceptions.Timeout:
        print(f"[Link] Youdao timeout for {url[:60]}, returning original URL")
        return [url]
    except Exception as e:
        print(f"[Link] Youdao fetch failed {url[:60]}: {e}\n{traceback.format_exc()}")
        return [url]

    html = r.text
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, 'html.parser')

    pre = soup.find('pre', id='content')
    if pre:
        text = pre.get_text('\n', strip=True)
        return split_paragraphs(text)

    content_div = soup.find('div', class_=lambda c: c and 'content' in c.lower()) if soup.find('div') else None
    if content_div:
        paragraphs = []
        for tag in content_div.find_all(['p', 'div', 'pre']):
            t = tag.get_text('\n', strip=True)
            if t:
                paragraphs.append(t)
        if paragraphs:
            return paragraphs

    for script in soup.find_all('script'):
        script.decompose()
    for style in soup.find_all('style'):
        style.decompose()
    body = soup.find('body')
    if body:
        text = body.get_text('\n', strip=True)
        lines = [l.strip() for l in text.split('\n') if l.strip() and len(l.strip()) > 10]
        return split_paragraphs('\n'.join(lines))

    return [url]


def fetch_docx(url):
    """下载 docx 到本地再解析,失败时返回原文链接。"""
    import requests as _req
    from pathlib import Path as _P

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    tmp = BASE_DIR / "tmp_docx_fetch.docx"
    if tmp.exists():
        try:
            tmp.unlink()
        except Exception:
            pass

    try:
        r = _HTTP.get(url, headers=headers, timeout=(10, 20), stream=True)
        r.raise_for_status()
        tmp.write_bytes(r.content)
    except Exception as e:
        print(f"[Link] Docx download failed {url[:60]}: {e}")
        return [url]

    if not tmp.exists() or tmp.stat().st_size == 0:
        print(f"[Link] Docx file empty or missing after download: {url[:60]}")
        return [url]

    try:
        from docx import Document
        doc = Document(str(tmp.resolve()))
        paragraphs = []
        for para in doc.paragraphs:
            t = para.text.strip()
            if t:
                paragraphs.append(t)
        return paragraphs if paragraphs else [url]
    except Exception as e:
        print(f"[Link] Docx parse failed {url[:60]}: {e}\n{traceback.format_exc()}")
        return [url]
    finally:
        try:
            tmp.unlink()
        except Exception:
            pass


def fetch_link_content(url):
    """根据 URL 类型调用对应解析器,返回段落列表。
    无法识别的链接类型返回原文链接(不丢失)。"""
    if not url:
        return []
    url = url.strip()
    if 'share.note.youdao.com' in url:
        return fetch_youdao_note(url)
    elif '.docx' in url.lower() or url.lower().endswith('.docx'):
        return fetch_docx(url)
    else:
        # 非 youdao/docx 的链接,返回原文链接(保留链接文本,不丢失)
        return [url]


def extract_urls(text):
    """从文本中提取所有 https URL"""
    return _EXTRACT_URL_RE.findall(text)


def _url_type(url):
    lower = (url or "").lower()
    if "share.note.youdao.com" in lower:
        return "youdao"
    if ".docx" in lower or lower.endswith(".docx"):
        return "docx"
    return "other"


def _link_ingest_entry(url, source="raw"):
    return {
        "url": url,
        "urlType": _url_type(url),
        "fetchStatus": "skipped",
        "source": source,
    }


def _append_link(url, link_entries, seen_link_urls, source="raw"):
    if not url:
        return
    cleaned = url.strip()
    if not cleaned.startswith(("http://", "https://")):
        return
    if cleaned in seen_link_urls:
        return
    seen_link_urls.add(cleaned)
    link_entries.append(_link_ingest_entry(cleaned, source=source))


# ============================================================
# 图片压缩(PowerShell + System.Drawing,无临时脚本文件)
# 图片类型自适应策略
# ============================================================
# 压缩阈值定义(单位:字节)
_COMPRESS_THRESHOLD_KB = 500        # > 500KB 才压缩
_RESIZE_MAX_DIM = 2048              # 最大尺寸 2048px
_JPEG_QUALITY_TEXT = 80             # 文字截图质量 80%(偏高保真)
_JPEG_QUALITY_OTHER = 65            # 其他图片质量 65%

def _classify_image(img_path):
    """返回图片类型:'text' | 'chart' | 'photo' | 'other'"""
    size = img_path.stat().st_size
    if size < 200 * 1024:
        return "text"          # 小图默认文字截图
    elif size > 2 * 1024 * 1024:
        return "photo"         # > 2MB 照片/复杂图
    else:
        return "chart"         # 中等大小,可能是 K 线等

def _compress_image(img_path, image_key):
    """用 PowerShell + System.Drawing 压缩图片,覆盖原文件。失败时静默使用原文件。"""
    import shutil
    from pathlib import Path as _P
    input_path = _P(img_path).resolve()
    output_path = _P(img_path).with_suffix(".compress.jpg").resolve()

    img_type = _classify_image(input_path)
    if img_type == "text":
        max_dim, quality = 2048, _JPEG_QUALITY_TEXT
    elif img_type == "chart":
        max_dim, quality = 2048, _JPEG_QUALITY_OTHER
    else:
        max_dim, quality = 1920, _JPEG_QUALITY_OTHER

    script = (
        f"Add-Type -AssemblyName System.Drawing; "
        f"$img = [System.Drawing.Image]::FromFile('{input_path}'); "
        f"$w = $img.Width; $h = $img.Height; "
        f"$ratio = 1.0; "
        f"if ($w -gt {max_dim} -or $h -gt {max_dim}) {{ "
        f"  if ($w -gt $h) {{ $ratio = [double]{max_dim} / $w }} "
        f"  else {{ $ratio = [double]{max_dim} / $h }} "
        f"}}; "
        f"$newW = [int]($w * $ratio); $newH = [int]($h * $ratio); "
        f"$bmp = New-Object System.Drawing.Bitmap($newW, $newH); "
        f"$g = [System.Drawing.Graphics]::FromImage($bmp); "
        f"$g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic; "
        f"$g.DrawImage($img, 0, 0, $newW, $newH); "
        f"$jpegCodec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object {{ $_.MimeType -eq 'image/jpeg' }}; "
        f"$ep = New-Object System.Drawing.Imaging.EncoderParameters(1); "
        f"$ep.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, {quality}); "
        f"$bmp.Save('{output_path}', $jpegCodec, $ep); "
        f"$g.Dispose(); $bmp.Dispose(); $img.Dispose(); "
        f"Start-Sleep -Milliseconds 200; "  # Give OS time to release file handle
        f"if (Test-Path '{output_path}') {{ Write-Output 'OK' }}"
    )
    try:
        result = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        if result.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
            try:
                sz_before = input_path.stat().st_size
                # Use shutil.move with error handling instead of replace
                shutil.move(str(output_path), str(input_path))
                sz_after = input_path.stat().st_size
                print(f"[OCR] Compressed {image_key}: {sz_before/1024:.0f}KB -> {sz_after/1024:.0f}KB type={img_type}")
            except OSError as e:
                # Windows file handle not released yet - retry once after brief delay
                if e.errno == 22:  # EINVAL
                    import time
                    time.sleep(0.5)
                    try:
                        sz_before = input_path.stat().st_size
                        shutil.move(str(output_path), str(input_path))
                        sz_after = input_path.stat().st_size
                        print(f"[OCR] Compressed (retry) {image_key}: {sz_before/1024:.0f}KB -> {sz_after/1024:.0f}KB type={img_type}")
                    except Exception as e2:
                        print(f"[OCR] Compression move retry failed for {image_key}: {e2}, using original")
                else:
                    print(f"[OCR] Compression move failed for {image_key}: {e}, using original")
    except Exception as e:
        print(f"[OCR] Compression failed for {image_key}: {e}")
    finally:
        if output_path.exists():
            try:
                output_path.unlink()
            except Exception:
                pass
    return img_path


# ============================================================
# 图片下载(并发)
# ============================================================
_DOWNLOAD_WORKERS = 6  # 下载并发线程数

# OCR 阶段产物: 真实文字 = "success"；"[图片]" 占位（pre_ocr 跳过 或 兜底）= "failed"。
# msgflowweb 的 MessageImage.ocrStatus 仅支持 pending/success/failed，所以用这两种之一。
_PLACEHOLDER = "[图片]"

def _image_ingest_entry(image_key: str, ocr_text):
    """序列化单张图片到 msgflowweb ingest payload。
    真实 OCR 文字 → success；占位/缺省 → failed。
    text 始终带上（即使是占位），让前端知道发生了什么。
    """
    if ocr_text and ocr_text != _PLACEHOLDER:
        return {"imageKey": image_key, "ocrText": ocr_text, "ocrStatus": "success"}
    return {"imageKey": image_key, "ocrText": ocr_text or "", "ocrStatus": "failed"}

def _download_image_single(args):
    """单张图片下载,供线程池调用。返回 (image_key, local_b64_or_None)"""
    image_key, message_id = args
    # Validate image_key: only allow alphanumeric, dash, underscore; prevent path traversal
    safe_key = re.sub(r'[^a-zA-Z0-9_-]', '', image_key)
    if not safe_key or safe_key != image_key:
        print(f"[OCR][download] Invalid image_key rejected: {image_key[:40]}...")
        return (image_key, None)
    img_path = BASE_DIR / f"tmp_ocr_{safe_key}.png"
    img_filename = img_path.name  # 相对文件名给 lark-cli 用
    if img_path.exists():
        try:
            img_path.unlink()
        except Exception:
            pass

    cmd = (
        f"& lark-cli im +messages-resources-download "
        f"--message-id '{message_id}' --file-key '{image_key}' "
        f"--type image --output '{img_filename}' 2>&1"
    )
    proc = subprocess.Popen(
        ["powershell", "-ExecutionPolicy", "Bypass", "-Command", cmd],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=build_env(), cwd=str(BASE_DIR),
        creationflags=subprocess.CREATE_NO_WINDOW
    )
    try:
        stdout, stderr = proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        print(f"[OCR][download] TIMEOUT >30s msg_id={message_id} image_key={image_key}")
        return (image_key, None)

    if not img_path.exists() or img_path.stat().st_size == 0:
        out = stdout.decode("utf-8", errors="replace").strip()
        try:
            err_json = json.loads(out)
            reason = err_json.get("error", {}).get("message", out[:200])
        except Exception:
            reason = out[:200]
        print(f"[OCR][download] FAILED image_key={image_key} reason={reason}")
        return (image_key, None)

    # 自适应压缩
    img_size = img_path.stat().st_size
    if img_size > _COMPRESS_THRESHOLD_KB * 1024:
        img_type = _classify_image(img_path)
        print(f"[OCR][compress] {image_key} size={img_size/1024:.1f}KB type={img_type}, compressing...")
        _compress_image(img_path, image_key)

    try:
        b64 = base64.b64encode(img_path.read_bytes()).decode("utf-8")
        img_path.unlink()
        return (image_key, b64)
    except Exception as e:
        print(f"[OCR] Read/delete image failed for {image_key}: {e}")
        return (image_key, None)


def _download_images_batch(items):
    """
    并发下载多张图片。
    items: list of (image_key, message_id)
    返回: dict {image_key: b64_string},未成功下载的 key 不存在于 dict 中
    """
    if not items:
        return {}
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=_DOWNLOAD_WORKERS) as executor:
        futures = {executor.submit(_download_image_single, (ik, mid)): ik for ik, mid in items}
        for future in concurrent.futures.as_completed(futures):
            try:
                image_key, b64 = future.result()
                if b64:
                    results[image_key] = b64
            except Exception as e:
                ik = futures[future]
                print(f"[OCR][download] thread exception {ik}: {e}")
    return results


# ============================================================
# OCR 引擎(调用 ocr_engine.py 批量接口)
# ============================================================
def ocr_images_batch(image_key_to_b64, filters, task_tid=None):
    """
    对已下载好的图片批量 OCR,严格保序。
    image_key_to_b64: dict {image_key: b64_string}
    task_tid: 若传入则同时写 logs/llm_task_N_YYYY-MM-DD.log
    返回: dict {image_key: ocr_text_or_None}
    """
    if not image_key_to_b64:
        return {}
    items = [(b64, ik) for ik, b64 in image_key_to_b64.items()]
    from importlib import import_module
    ocr_mod = import_module("ocr_engine")
    ocr_results = ocr_mod.ocr_batch(items, task_tid=task_tid)
    return {ik: text for ik, text in zip(image_key_to_b64.keys(), ocr_results)}


def _extract_text_and_images_legacy(body_content):
    """从 Feishu post body.content 解析纯文本和图片列表"""
    if not body_content:
        return [], []
    try:
        obj = json.loads(body_content)
    except Exception:
        return [body_content], []

    text_parts = []
    image_keys = []
    content = obj.get("content", [])
    for group in content:
        if not isinstance(group, list):
            continue
        for inner in group:
            if not isinstance(inner, list):
                if isinstance(inner, dict):
                    tag = inner.get("tag")
                    if tag == "text":
                        text_parts.append(inner.get("text", ""))
                    elif tag == "img":
                        ik = inner.get("image_key", "")
                        if ik:
                            image_keys.append(ik)
                    elif tag == "a":
                        # Feishu 超链接标签: 只输出 href 原样文本
                        href = inner.get("attrs", {}).get("href", "")
                        if href:
                            text_parts.append(href)
                        else:
                            text_parts.append(inner.get("text", ""))
                    elif tag == "hr":
                        text_parts.append("-----")
            else:
                for seg in inner:
                    if isinstance(seg, dict):
                        tag = seg.get("tag")
                        if tag == "text":
                            text_parts.append(seg.get("text", ""))
                        elif tag == "img":
                            ik = seg.get("image_key", "")
                            if ik:
                                image_keys.append(ik)
                        elif tag == "a":
                            href = seg.get("attrs", {}).get("href", "")
                            if href:
                                text_parts.append(href)
                            else:
                                text_parts.append(seg.get("text", ""))
                    elif tag == "hr":
                        text_parts.append("-----")
    return text_parts, image_keys


def _append_image_key(node, image_keys, seen_image_keys):
    attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
    image_key = node.get("image_key") or attrs.get("image_key")
    if image_key and image_key not in seen_image_keys:
        seen_image_keys.add(image_key)
        image_keys.append(image_key)


def _extract_rich_parts(node, text_parts, image_keys, seen_image_keys, link_entries=None, seen_link_urls=None):
    if isinstance(node, list):
        for item in node:
            _extract_rich_parts(item, text_parts, image_keys, seen_image_keys, link_entries, seen_link_urls)
        return

    if not isinstance(node, dict):
        return

    tag = node.get("tag")
    if tag == "text":
        text_parts.append(node.get("text", ""))
    elif tag == "img":
        _append_image_key(node, image_keys, seen_image_keys)
    elif tag == "a":
        attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
        href = attrs.get("href") or ""
        if link_entries is not None and seen_link_urls is not None:
            _append_link(href, link_entries, seen_link_urls, source="rich_a")
        text_parts.append(href or node.get("text", ""))
    elif tag == "hr":
        text_parts.append("-----")
    elif node.get("image_key"):
        _append_image_key(node, image_keys, seen_image_keys)

    for value in node.values():
        if isinstance(value, (dict, list)):
            _extract_rich_parts(value, text_parts, image_keys, seen_image_keys, link_entries, seen_link_urls)


def extract_text_and_images(body_content):
    """Parse Feishu rich text and collect plain text plus image keys."""
    if not body_content:
        return [], [], []
    try:
        obj = json.loads(body_content)
    except Exception:
        links = []
        seen_link_urls = set()
        for url in extract_urls(body_content):
            _append_link(url, links, seen_link_urls, source="raw_text")
        return [body_content], [], links

    text_parts = []
    image_keys = []
    links = []
    seen_link_urls = set()
    _extract_rich_parts(obj.get("content", obj), text_parts, image_keys, set(), links, seen_link_urls)
    for part in text_parts:
        for url in extract_urls(part):
            _append_link(url, links, seen_link_urls, source="raw_text")
    return text_parts, image_keys, links


def extract_text(body_content):
    """兼容旧接口:只返回纯文本"""
    parts, _, _ = extract_text_and_images(body_content)
    return "\n".join(parts)


def _parse_cursor(cur_path):
    """
    解析 cursor 文件，返回 (msg_id, create_time_str) 或 (None, None)。
    格式：msg_id|create_time（create_time 为 13 位毫秒时间戳字符串）
    兼容旧格式：纯 msg_id（无 |）时返回 (msg_id, "")
    """
    if not cur_path.exists():
        return None, None
    content = cur_path.read_text(encoding="utf-8").strip()
    if not content:
        return None, None
    if "|" in content:
        parts = content.split("|", 1)
        return parts[0], parts[1] if len(parts) > 1 else ""
    # 兼容旧格式：纯 msg_id
    return content, ""


def _write_cursor(cur_path, msg_id, create_time_str):
    """写入 cursor，格式 msg_id|create_time"""
    cur_path.write_text(f"{msg_id}|{create_time_str}", encoding="utf-8")


def _normalize_chat_ids(raw_chat_ids):
    """将 chat_ids 规范化为 list[dict],支持旧格式 [str] 和新格式 [{chat_id, chat_group_name}]。"""
    if not raw_chat_ids:
        return []
    result = []
    for item in raw_chat_ids:
        if isinstance(item, str):
            result.append({"chat_id": item})
        elif isinstance(item, dict):
            result.append(item)
    return result


def process_task(tid, task, filters, notify_ids=None, cfg=None):
    """
    处理一个 Task(支持多 chat_ids + 多 webhooks)。
    每个 chat_id 独立拉取、独立 cursor,按空行分段推送至所有 webhooks。
    """
    group_name = task.get("group_name", "task")
    webhooks = task.get("webhooks", [])
    raw_chat_ids = task.get("chat_ids", [])
    normalized = _normalize_chat_ids(raw_chat_ids)
    init_time = task.get("init_time", "")
    ts = None
    if init_time:
        try:
            ts = int(time.mktime(time.strptime(init_time, "%Y-%m-%d %H:%M:%S")))
        except Exception:
            ts = None

    total_count = 0
    ingest_queue = []  # 收集成功推送的消息，用于同步到 msgflowweb
    channel_uuid = task.get("channelUuid", "")

    def ingest_flush():
        return _flush_ingest_queue(channel_uuid, ingest_queue, cfg)
    for entry in normalized:
        chat_id = entry.get("chat_id")
        chat_group_name = entry.get("chat_group_name", group_name)  # 无 per-chat 名则用 task group_name
        cnt = _process_one_chat(tid, task, chat_id, group_name, webhooks, ts, filters, chat_group_name, notify_ids, ingest_queue, ingest_flush)
        total_count += cnt

    print(f"[Task {tid}] {group_name} done. Sent {total_count} msgs across {len(normalized)} chat(s).")

    # 同步完成后推送到 msgflowweb
    if channel_uuid and ingest_queue:
        ingest_flush()


def _process_one_chat(tid, task, chat_id, group_name, webhooks, ts, filters, chat_group_name=None, notify_ids=None, ingest_queue=None, ingest_flush=None):
    with _chat_file_lock(chat_id) as acquired:
        if not acquired:
            print(f"[{tid}] Chat {chat_id} is locked by another worker, skipping this cycle")
            return 0
        return _process_one_chat_locked(tid, task, chat_id, group_name, webhooks, ts, filters, chat_group_name, notify_ids, ingest_queue, ingest_flush)


def _process_one_chat_locked(tid, task, chat_id, group_name, webhooks, ts, filters, chat_group_name=None, notify_ids=None, ingest_queue=None, ingest_flush=None):
    """处理单个 chat_id 的消息拉取与推送
    chat_group_name: 用于多 chat_id 时卡片头部的来源群名称显示"""
    cur = STATE_DIR / f"{chat_id}_cursor.txt"
    tmp = STATE_DIR / f"{chat_id}_processed.tmp"
    url_seen = STATE_DIR / f"{chat_id}_urls.txt"

    last_id, last_ct = "", ""
    if cur.exists():
        raw = cur.read_text(encoding="utf-8").strip()
        if raw:
            if "|" in raw:
                last_id, last_ct = raw.split("|", 1)
            else:
                # 兼容旧格式：纯 msg_id
                last_id = raw

    # 全局URL去重集合(跨消息、跨session持久化)
    # 限制最大条数防止 OOM，超出时清理最旧的一半
    _SEEN_URL_MAX = 50000
    seen_urls = set()
    if url_seen.exists():
        lines = url_seen.read_text(encoding="utf-8").splitlines()
        for line in lines:
            if line.strip():
                seen_urls.add(line.strip())
        if len(seen_urls) > _SEEN_URL_MAX:
            sorted_urls = sorted(seen_urls)
            seen_urls = set(sorted_urls[len(sorted_urls)//2:])

    seen_urls_changed = False

    if not last_id:
        # 首次运行:用 init_time 找到 >= init_time 的最早消息作为起点
        if init_time := task.get("init_time", "") and ts:
            print(f"[{tid}] First run for chat {chat_id}, finding start from init_time={init_time} (ts={ts})...")
            r = run_lark("get", "/open-apis/im/v1/messages", params={
                "container_id_type": "chat",
                "container_id": chat_id,
                "page_size": 1,
                "direction": "ASC",
                "start_time": str(ts)
            }, timeout=20)
            items = r.get("data", {}).get("items", [])
            if r.get("code") == 0 and items:
                last_id = items[0]["message_id"]
                last_ct = items[0].get("create_time", "") or ""
                print(f"[{tid}] Chat {chat_id} start from init_time: msg_id={last_id}, ct={last_ct}")
                # 立即写 cursor（只接受数字格式的 create_time，字符串格式跳过）
                if last_id and last_ct and last_ct.isdigit() and len(last_ct) >= 13:
                    cur.write_text(f"{last_id}|{last_ct}", encoding="utf-8")
                    print(f"[{tid}] Chat {chat_id} cursor written: {last_id}|{last_ct}")
                else:
                    print(f"[{tid}] Chat {chat_id} init_time msg has no valid create_time (got: {last_ct!r}), will use page_token later")
            else:
                print(f"[{tid}] Chat {chat_id} init_time query failed: code={r.get('code')}")
            if _check_auth_error(r):
                send_notify(f"🔑 Task {tid} Auth Expired\n\n{group_name}\n需要重新登录 lark-cli auth login", notify_ids=notify_ids)
                sys.exit(1)
        else:
            # cursor 丢失且无 init_time：拉取最新消息，用其 msg_id 和 create_time 作为 cursor
            print(f"[{tid}] Chat {chat_id} no cursor, no init_time - fetching latest message...")
            r_latest = run_lark("get", "/open-apis/im/v1/messages", params={
                "container_id_type": "chat",
                "container_id": chat_id,
                "page_size": 1,
                "direction": "DESC"
            }, timeout=15)
            items_latest = r_latest.get("data", {}).get("items", [])
            if r_latest.get("code") == 0 and items_latest:
                latest_item = items_latest[0]
                last_id = latest_item["message_id"]
                last_ct = latest_item.get("create_time", "")
                # 立即写入 cursor，防止下次重启再丢失
                if last_id and last_ct and last_ct.isdigit() and len(last_ct) >= 13:
                    cur.write_text(f"{last_id}|{last_ct}", encoding="utf-8")
                    print(f"[{tid}] Chat {chat_id} cursor restored: msg_id={last_id}, ct={last_ct}")
                    return 0  # 只建立 cursor，不处理历史消息
            elif _check_auth_error(r_latest):
                send_notify(f"🔑 Task {tid} Auth Expired\n\n{group_name}\n需要重新登录 lark-cli auth login", notify_ids=notify_ids)
                sys.exit(1)
            else:
                print(f"[{tid}] Chat {chat_id} failed to fetch latest message, skipping")
                return 0

    tmp.write_text(last_id, encoding="utf-8")
    has_more = True
    page = ""
    count = 0
    header_label = chat_group_name if len(_normalize_chat_ids(task.get("chat_ids", []))) > 1 else None
    ingest_only = bool(task.get("channelUuid")) and not webhooks and task.get("ocr_for_ingest_only") is not True
    url_patterns = filters.get("url_patterns", [])
    url_pattern_res = [
        re.compile(r"https?://" + re.escape(pat) + r"[^\s]*")
        for pat in url_patterns
    ] if url_patterns else []

    # 续跑：用 cursor 中存储的 create_time（不需要查 API）
    # 只接受数字格式（13 位毫秒时间戳），字符串格式（如 "2026-05-29 15:20"）则降级用 ts 或 start_time
    if last_ct and last_ct.isdigit() and len(last_ct) >= 13:
        try:
            last_ct_sec = int(last_ct[:10])
            resume_ts = last_ct_sec + 2
            start_time_str = str(resume_ts)
            print(f"[{tid}] Chat {chat_id} resume from cursor ct={last_ct}, start_time={start_time_str}")
        except Exception:
            start_time_str = None
    elif ts:
        start_time_str = str(ts)
    else:
        start_time_str = None

    while has_more:
        p = {"container_id_type": "chat", "container_id": chat_id,
             "page_size": 50, "direction": "ASC"}
        if page:
            p["page_token"] = page
        elif start_time_str:
            p["start_time"] = start_time_str
            start_time_str = None

        # 防御性断言：start_time 和 page_token 绝对不能同时传给 messages list API
        # 否则飞书 API 会退化为从群最早消息开始拉取
        if "start_time" in p and "page_token" in p:
            send_notify(f"⚠️ Task {tid} {group_name} 同时有 start_time 和 page_token！请检查代码！", notify_ids=notify_ids)
            raise RuntimeError(f"[Bug] Chat {chat_id} 传了 start_time + page_token 给 messages list API")

        r = run_lark("get", "/open-apis/im/v1/messages", params=p, timeout=15)
        if r.get("code") != 0:
            err_msg = f"API err {r.get('code')}: {r.get('msg', '')}"
            print(f"[{tid}] Chat {chat_id} {err_msg}")
            if _check_auth_error(r):
                send_notify(f"🔑 Task {tid} Auth Expired\n\n{group_name}\n需要重新登录 lark-cli auth login", notify_ids=notify_ids)
                break
            send_notify(f"❌ Task {tid} / Chat {chat_id} API Error\n\n{group_name}\n{err_msg}", notify_ids=notify_ids)
            break

        items = r.get("data", {}).get("items", [])
        if not items:
            has_more = False
            break

        for item in items:
            msg_id = item.get("message_id", "")
            ct = item.get("create_time", "") or ""
            ymd_hms = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(ct[:10]))) if ct.isdigit() and len(ct) >= 13 else "??:??"

            body_content = item.get("body", {}).get("content", "")
            text_parts, image_keys, raw_links = extract_text_and_images(body_content)
            if raw_links:
                print(f"[{tid}] Chat {chat_id} raw links detected msg={msg_id[:20]} count={len(raw_links)}")

            # 多 chat_id 时用 chat_group_name 作为卡片头部标签,单一 chat_id 不显示
            # ============================================================
            # 黑名单 URL 检测（检测原生文本，未过滤前）
            # ============================================================
            raw_text_for_check = "".join(text_parts)
            if url_pattern_res and raw_text_for_check:
                has_blacklisted = False
                for url_re in url_pattern_res:
                    if url_re.search(raw_text_for_check):
                        has_blacklisted = True
                        break
                if has_blacklisted:
                    print(f"[{tid}] Chat {chat_id} blacklisted URL detected, discarding: {msg_id[:20]}...")
                    if ingest_queue is not None and raw_links:
                        ts_sec = int(ct) // 1000 if ct and ct.isdigit() else int(time.time())
                        ingest_queue.append({
                            "feishuMsgId": msg_id,
                            "content": raw_text_for_check or raw_links[0].get("url", ""),
                            "createdAt": datetime.datetime.utcfromtimestamp(ts_sec).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "links": json.dumps(raw_links, ensure_ascii=False),
                        })
                        print(
                            f"[{tid}] Chat {chat_id} preserved blacklisted links for ingest "
                            f"msg={msg_id[:20]} links={len(raw_links)}"
                        )
                        if ingest_flush is not None:
                            ingest_flush()
                    send_notify(f"🚫 Task {tid} Blacklisted URL\n\n{group_name}\nmsg_id={msg_id[:30]}...", notify_ids=notify_ids)
                    if msg_id:
                        _write_cursor(cur, msg_id, ct)
                    continue

            # ============================================================
            # 组装消息内容：文字 + 图片 OCR 结果（或 [图片]）
            # 全部组装好后，再统一过 filter_content
            # ============================================================
            pre_ocr = task.get("pre_ocr")

            # 图片处理：OCR 或 pre_ocr 跳过
            img_ocr_results = {}  # {img_key: ocr_text}
            skip_ocr = ingest_only or bool(pre_ocr and not raw_text_for_check.startswith(pre_ocr))

            if image_keys:
                if skip_ocr:
                    # 跳过 OCR，图片直接标记为 [图片] 占位
                    reason = "ingest_only" if ingest_only else "pre_ocr"
                    print(f"[{tid}] Chat {chat_id} {reason} skip OCR for msg: {msg_id[:20]}...")
                    for ik in image_keys:
                        img_ocr_results[ik] = "[图片]"
                else:
                    # 正常 OCR：并发下载 + 并发 OCR
                    download_items = [(ik, msg_id) for ik in image_keys]
                    key_to_b64 = _download_images_batch(download_items)
                    img_ocr_results = ocr_images_batch(key_to_b64, filters, task_tid=tid)
                    # 兜底：下载/Ocr 失败的图片标记为 [图片]
                    for ik in image_keys:
                        img_ocr_results.setdefault(ik, "[图片]")

            # 组装最终文本：文字段落 + 各图片 OCR 结果，按消息内顺序排列
            final_content_parts = []

            # 先加文字
            if raw_text_for_check:
                final_content_parts.append(raw_text_for_check)
            elif image_keys and ingest_only:
                final_content_parts.append("[图片]")

            # 再按图片 key 顺序追加 OCR 结果（只在有内容时追加，避免全 [图片] 时重复）
            has_meaningful_ocr = any(
                v and v != "[图片]" for v in img_ocr_results.values()
            )
            if has_meaningful_ocr:
                for ik in image_keys:
                    ocr_text = img_ocr_results.get(ik, "[图片]")
                    if ocr_text and ocr_text != "[图片]":
                        final_content_parts.append(ocr_text)

            # 合并成最终文本
            final_text = "\n".join(final_content_parts).strip()

            # 没有文字也没有有效 OCR 结果 → 跳过（不可能正常消息）
            if not final_text:
                print(f"[{tid}] Chat {chat_id} empty message, skipping: {msg_id[:20]}...")
                if msg_id:
                    _write_cursor(cur, msg_id, ct)
                continue

            # ============================================================
            # filter_content 前缀过滤（在 OCR 之后、发送卡片之前）
            # ============================================================
            filter_content = task.get("filter_content")
            if filter_content:
                matched = False
                if isinstance(filter_content, list):
                    matched = any(final_text.startswith(fc) for fc in filter_content)
                else:
                    matched = final_text.startswith(filter_content)
                if not matched:
                    print(f"[{tid}] Chat {chat_id} filter_content not matched, discarding: {msg_id[:20]} raw={final_text[:60]!r}")
                    if msg_id:
                        _write_cursor(cur, msg_id, ct)
                    continue

            # ============================================================
            # 清理、去重、发送卡片
            # ============================================================
            clean = clean_text(final_text,
                               kws=filters.get("keywords"),
                               url_patterns=url_patterns,
                               url_pattern_res=url_pattern_res)

            # 清理后文本变空（只剩被过滤的 URL 等）→ 丢弃整条消息
            if not clean:
                print(f"[{tid}] Chat {chat_id} cleaned text empty (filtered URL only), discarding: {msg_id[:20]}...")
                if msg_id:
                    _write_cursor(cur, msg_id, ct)
                continue

            # 追踪文本中的 URL（用于去重记录，文本本身仍按原文展示）
            urls_in_clean = extract_urls(clean)
            for url in urls_in_clean:
                if url not in seen_urls:
                    seen_urls.add(url)
                    seen_urls_changed = True

            ingest_links = list(raw_links)
            ingest_link_seen = {entry.get("url") for entry in ingest_links}
            for url in urls_in_clean:
                _append_link(url, ingest_links, ingest_link_seen, source="clean_text")
            if ingest_links:
                print(
                    f"[{tid}] Chat {chat_id} ingest links msg={msg_id[:20]} "
                    f"raw={len(raw_links)} clean={len(urls_in_clean)} total={len(ingest_links)}"
                )

            # 拆分段落，逐段发卡
            paragraphs = split_paragraphs(clean)
            for para_idx, para in enumerate(paragraphs):
                # 判断文本是否已含时间格式（避免重复加时间 head）
                # 匹配纯时间格式如 2026-05-29 15:24:42 或 2026-05-29 15:24
                skip_time_head = bool(_TIME_HEAD_RE.search(para))
                ok = _send_card(para, ymd_hms, webhooks, tid, group_name, header_label=header_label, skip_time_head=skip_time_head)
                if not ok:
                    print(f"[{tid}] __PUSH_FAIL__")
                    send_notify(f"❌ Task {tid} Webhook Fail\n\n{group_name}\nmsg_id={msg_id[:30]}...", notify_ids=notify_ids)
                else:
                    print(f"[{tid}] __PUSH_OK__")
                    if ingest_queue is not None:
                        ts_sec = int(ct) // 1000 if ct and ct.isdigit() else int(time.time())
                        # images 只挂在第一条 ingest 消息上：msgflowweb 按 feishuMsgId 唯一，
                        # 后续段落若带 images 会被 P2002 拒收，等于浪费带宽。
                        # 每张图带上 OCR 文本与状态，msgflowweb 直接写 MessageImage 表。
                        first_para = (para_idx == 0)
                        images_payload = None
                        if first_para and image_keys:
                            images_payload = json.dumps([
                                _image_ingest_entry(ik, img_ocr_results.get(ik))
                                for ik in image_keys
                            ], ensure_ascii=False)
                        links_payload = None
                        if first_para and ingest_links:
                            links_payload = json.dumps(ingest_links, ensure_ascii=False)
                        ingest_queue.append({
                            "feishuMsgId": msg_id,
                            "content": para,
                            "createdAt": datetime.datetime.utcfromtimestamp(ts_sec).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            **({"images": images_payload} if images_payload else {}),
                            **({"links": links_payload} if links_payload else {}),
                        })
                        if ingest_flush is not None:
                            ingest_flush()
                count += 1
                print(f"[{tid}] Chat {chat_id} sent card: {msg_id[:20]}...")

            # 每条消息处理完成后写入 cursor
            if msg_id:
                _write_cursor(cur, msg_id, ct)

        page = r.get("data", {}).get("page_token", "")
        has_more = r.get("data", {}).get("has_more", False)
        if not has_more:
            break
        time.sleep(0.2)

    if seen_urls_changed:
        url_seen.write_text("\n".join(sorted(seen_urls)), encoding="utf-8")

    return count


def main():
    target = sys.argv[1] if len(sys.argv) > 1 else None
    with open(CONFIG_FILE, encoding="utf-8-sig") as f:
        cfg = json.load(f)
    flt = cfg.get("global_filters", {})
    notify_user_id = cfg.get("notify_user_id") or []
    if isinstance(notify_user_id, str):
        notify_user_id = [notify_user_id]
    for i, t in enumerate(cfg.get("tasks", [])):
        tid = i + 1
        if target and int(target) != tid:
            continue
        try:
            print(f"Task {tid} running...")
            process_task(tid, t, flt, notify_ids=notify_user_id, cfg=cfg)
        except Exception as e:
            import traceback
            tb_str = ""
            try:
                tb_str = "\n".join(traceback.format_exception(type(e), e, e.__traceback__))
            except Exception:
                tb_str = str(e)
            err_msg = f"[Task {tid} CRASH] {type(e).__name__}: {e}\n{tb_str[:500]}"
            print(err_msg, file=sys.stderr)
            send_notify(f"❌ Task {tid} Failed\n\n{err_msg[:500]}", notify_ids=notify_user_id)


if __name__ == "__main__":
    main()
