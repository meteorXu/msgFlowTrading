from pathlib import Path


MAX_SEEN_URLS = 50_000


def load_seen_urls(path, max_urls=MAX_SEEN_URLS):
    url_path = Path(path)
    if not url_path.exists():
        return set()

    seen_urls = {
        line.strip()
        for line in url_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    if len(seen_urls) <= max_urls:
        return seen_urls

    sorted_urls = sorted(seen_urls)
    return set(sorted_urls[len(sorted_urls) // 2:])


def save_seen_urls(path, seen_urls):
    Path(path).write_text("\n".join(sorted(seen_urls)), encoding="utf-8")
