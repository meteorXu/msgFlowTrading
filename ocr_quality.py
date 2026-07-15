import re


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
    value = re.sub(r"[\s,，.。:：;；!！?？'\"“”‘’`\-\[\]\(\){}<>《》【】|\\/]+", "", value)
    return value


def collapse_repeated_lines(text):
    lines = _non_empty_lines(text or "")
    if len(lines) <= 1:
        return (text or "").strip()
    collapsed = []
    current_group = []
    current_key = None
    for line in lines:
        key = _normalize_compare_line(line)
        if current_group and key == current_key and key:
            current_group.append(line)
            continue
        if current_group:
            collapsed.append(max(current_group, key=lambda item: (len(item), item.count("，"), item.count(","))))
        current_group = [line]
        current_key = key
    if current_group:
        collapsed.append(max(current_group, key=lambda item: (len(item), item.count("，"), item.count(","))))
    return "\n".join(collapsed).strip()


def classify_ocr_text(text):
    """返回 'empty' | 'loop' | 'good'。"""
    t = (text or "").strip()
    if not t:
        return "empty"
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
