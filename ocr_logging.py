import datetime
import json
import sys
import threading
from pathlib import Path


BASE_DIR = Path(__file__).parent.resolve()
LOG_DIR = BASE_DIR / "logs"
_log_lock = threading.Lock()


def _get_llm_count_file():
    today = datetime.date.today().isoformat()
    return LOG_DIR / f"llm_call_count_{today}.txt"


def get_llm_count_today():
    fpath = _get_llm_count_file()
    try:
        with _log_lock:
            return int(fpath.read_text().strip()) if fpath.exists() else 0
    except Exception:
        return 0


def increment_llm_count():
    fpath = _get_llm_count_file()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with _log_lock:
        try:
            count = int(fpath.read_text().strip()) if fpath.exists() else 0
        except Exception:
            count = 0
        count += 1
        fpath.write_text(str(count), encoding="utf-8")
    return count


def _get_llm_log_file(task_tid=None):
    today = datetime.date.today().isoformat()
    if task_tid:
        return LOG_DIR / f"llm_task_{task_tid}_{today}.log"
    return LOG_DIR / f"llm_{today}.log"


def llm_log(msg, level="INFO", task_tid=None):
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = get_llm_count_today()
    line = f"[{now}][{level}][TID={task_tid}] {msg} (today_llm_calls={total})"
    print(line, file=sys.stderr)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with _log_lock:
        with open(_get_llm_log_file(), "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if task_tid:
            with open(_get_llm_log_file(task_tid), "a", encoding="utf-8") as f:
                f.write(line + "\n")


def _get_ocr_log_file(task_tid=None):
    today = datetime.date.today().isoformat()
    if task_tid:
        return LOG_DIR / f"ocr_task_{task_tid}_{today}.log"
    return LOG_DIR / f"ocr_{today}.log"


def ocr_log(msg, level="INFO", task_tid=None):
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{now}][{level}][TID={task_tid}] {msg}"
    print(line, file=sys.stderr)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with open(_get_ocr_log_file(task_tid), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _ocr_events_file():
    today = datetime.date.today().isoformat()
    return LOG_DIR / f"ocr_events_{today}.jsonl"


def ocr_event(ev: dict):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    ev = {"ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), **ev}
    try:
        with _log_lock:
            with open(_ocr_events_file(), "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    except Exception as exc:
        print(f"[OCR] event log failed: {exc}", file=sys.stderr)
