import re


_PROMPT_ECHO_MARKERS = (
    "\u6211\u6ce8\u610f\u5230\u60a8\u8981\u6c42",
    "\u53ea\u8f93\u51fa\u56fe\u7247\u4e2d\u53ef\u89c1\u7684\u539f\u59cb\u6587\u5b57",
    "\u6211\u9700\u8981\u8bda\u5b9e\u5730\u544a\u77e5\u60a8\u8fd9\u4e2a\u60c5\u51b5",
    "\u6839\u636e\u60a8\u63d0\u4f9b\u7684\u6587\u672c",
    "\u4ee5\u4e0b\u662f\u5b8c\u6574\u5185\u5bb9",
)

_PROMPT_ECHO_STRONG_MARKERS = (
    "\u6211\u6ce8\u610f\u5230\u60a8\u8981\u6c42",
    "\u6211\u9700\u8981\u8bda\u5b9e\u5730\u544a\u77e5\u60a8\u8fd9\u4e2a\u60c5\u51b5",
    "\u6839\u636e\u60a8\u63d0\u4f9b\u7684\u6587\u672c\uff0c\u4ee5\u4e0b\u662f\u5b8c\u6574\u5185\u5bb9",
)


def _max_consecutive_repeat(tokens):
    best = cur = 1 if tokens else 0
    for i in range(1, len(tokens)):
        cur = cur + 1 if tokens[i] == tokens[i - 1] else 1
        if cur > best:
            best = cur
    return best


def _non_empty_lines(text):
    return [line.strip() for line in text.splitlines() if line.strip()]


def _normalize_compare_line(text):
    value = (text or "").strip().lower()
    value = re.sub(r"[\s,\.:;!?\u3002\uff0c\uff1b\uff1a\uff01\uff1f\"'\u201c\u201d\u2018\u2019\-\[\]\(\){}<>\\/]+", "", value)
    return value


def _looks_like_prompt_echo(text):
    head = "\n".join(_non_empty_lines(text or "")[:6])[:400]
    if not head:
        return False
    if any(marker in head for marker in _PROMPT_ECHO_STRONG_MARKERS):
        return True
    hits = sum(1 for marker in _PROMPT_ECHO_MARKERS if marker in head)
    return hits >= 2


def collapse_repeated_lines(text):
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    blocks = []
    for block in re.split(r"\n[ \t]*\n+", normalized):
        lines = [line.strip() for line in block.split("\n")]
        lines = [line for line in lines if line]
        if not lines:
            continue

        collapsed = []
        current_group = []
        current_key = None
        for line in lines:
            key = _normalize_compare_line(line)
            if current_group and key == current_key and key:
                current_group.append(line)
                continue
            if current_group:
                collapsed.append(max(current_group, key=lambda item: (len(item), item.count(","), item.count("."))))
            current_group = [line]
            current_key = key
        if current_group:
            collapsed.append(max(current_group, key=lambda item: (len(item), item.count(","), item.count("."))))
        blocks.append("\n".join(collapsed))
    return "\n\n".join(blocks).strip()


def classify_ocr_text(text):
    t = (text or "").strip()
    if not t:
        return "empty"
    if _looks_like_prompt_echo(t):
        return "prompt_echo"
    lines = _non_empty_lines(t)
    normalized_lines = [_normalize_compare_line(line) for line in lines if _normalize_compare_line(line)]
    if len(normalized_lines) >= 3 and len(set(normalized_lines)) <= max(1, len(normalized_lines) // 3):
        return "loop"
    if len(normalized_lines) >= 2 and len(set(normalized_lines)) == 1:
        return "loop"
    if normalized_lines:
        counts = {}
        for line in normalized_lines:
            counts[line] = counts.get(line, 0) + 1
        if max(counts.values()) >= max(3, len(normalized_lines) - 1):
            return "loop"
    if len(lines) >= 3 and len(set(lines)) <= max(1, len(lines) // 3):
        return "loop"
    if len(lines) >= 2 and len(set(lines)) == 1:
        return "loop"
    toks = t.split()
    if _max_consecutive_repeat(toks) >= 15:
        return "loop"
    if len(toks) > 1 and len(t) > 200 and len(set(toks)) / len(toks) < 0.25:
        return "loop"
    if len(t) > 300:
        for length in (6, 8, 10, 12):
            if t.count(t[:length]) > 12:
                return "loop"
    return "good"
