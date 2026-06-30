def _max_consecutive_repeat(tokens):
    best = cur = 1 if tokens else 0
    for i in range(1, len(tokens)):
        cur = cur + 1 if tokens[i] == tokens[i - 1] else 1
        if cur > best:
            best = cur
    return best


def _non_empty_lines(text):
    return [line.strip() for line in text.splitlines() if line.strip()]


def classify_ocr_text(text):
    """返回 'empty' | 'loop' | 'good'。"""
    t = (text or "").strip()
    if not t:
        return "empty"
    lines = _non_empty_lines(t)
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
