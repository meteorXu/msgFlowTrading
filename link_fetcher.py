#!/usr/bin/env python3
"""Link content fetchers for Youdao notes and docx files."""

import re
import traceback
import zipfile
from html import unescape

from content_filter import split_paragraphs


def fetch_youdao_note(http_session, url):
    """抓取有道云笔记分享页面正文,按空行分段返回。"""
    import requests as _req

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "text/html,application/xhtml+xml",
    }
    try:
        r = http_session.get(url, headers=headers, timeout=(10, 20), allow_redirects=True)
        r.raise_for_status()
        r.encoding = r.apparent_encoding or "utf-8"
    except _req.exceptions.Timeout:
        print(f"[Link] Youdao timeout for {url[:60]}, returning original URL")
        return [url]
    except Exception as e:
        print(f"[Link] Youdao fetch failed {url[:60]}: {e}\n{traceback.format_exc()}")
        return [url]

    html = r.text
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")

    pre = soup.find("pre", id="content")
    if pre:
        text = pre.get_text("\n", strip=True)
        return split_paragraphs(text)

    content_div = soup.find("div", class_=lambda c: c and "content" in c.lower()) if soup.find("div") else None
    if content_div:
        paragraphs = []
        for tag in content_div.find_all(["p", "div", "pre"]):
            t = tag.get_text("\n", strip=True)
            if t:
                paragraphs.append(t)
        if paragraphs:
            return paragraphs

    for script in soup.find_all("script"):
        script.decompose()
    for style in soup.find_all("style"):
        style.decompose()
    body = soup.find("body")
    if body:
        text = body.get_text("\n", strip=True)
        lines = [l.strip() for l in text.split("\n") if l.strip() and len(l.strip()) > 10]
        return split_paragraphs("\n".join(lines))

    return [url]


def fetch_docx(http_session, base_dir, url):
    """下载 docx 到本地再解析,失败时返回原文链接。"""
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    tmp = base_dir / "tmp_docx_fetch.docx"
    if tmp.exists():
        try:
            tmp.unlink()
        except Exception:
            pass

    try:
        r = http_session.get(url, headers=headers, timeout=(10, 20), stream=True)
        r.raise_for_status()
        tmp.write_bytes(r.content)
    except Exception as e:
        print(f"[Link] Docx download failed {url[:60]}: {e}")
        return [url]

    if not tmp.exists() or tmp.stat().st_size == 0:
        print(f"[Link] Docx file empty or missing after download: {url[:60]}")
        return [url]

    try:
        paragraphs = []
        with zipfile.ZipFile(str(tmp.resolve())) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
        for paragraph in re.split(r"</w:p>", xml):
            texts = [
                re.sub(r"^<w:t\b[^>]*>|</w:t>$", "", node)
                for node in re.findall(r"<w:t\b[^>]*>[\s\S]*?</w:t>", paragraph)
            ]
            t = unescape("".join(texts)).strip()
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


def fetch_link_content(http_session, base_dir, url):
    """根据 URL 类型调用对应解析器,返回段落列表。"""
    if not url:
        return []
    url = url.strip()
    if "share.note.youdao.com" in url:
        return fetch_youdao_note(http_session, url)
    if ".docx" in url.lower() or url.lower().endswith(".docx"):
        return fetch_docx(http_session, base_dir, url)
    return [url]
