#!/usr/bin/env python3
"""拉取档位（poll tier）—— 与 Web 侧 src/lib/poll-tier.ts 保持一致。

采集侧此前只有一个全局间隔,所有频道共用一个定时器、一个并行池、一轮跑完全部
task 的批处理。频道数一多,一轮的墙钟时间线性增长,最急的频道(7×24 快讯)
只能等整轮跑完 —— 这是结构问题,调参数解决不了。

分档之后:
  fast   高频/重要频道,独立定时器(默认 15s)
  normal 绝大多数频道(默认沿用 fetch_interval_seconds)
  slow   研报/中长线等不依赖时效的频道(默认 60s)

三条通道各自跑自己的批次,互不排队。
"""

POLL_TIER_FAST = "fast"
POLL_TIER_NORMAL = "normal"
POLL_TIER_SLOW = "slow"

POLL_TIERS = (POLL_TIER_FAST, POLL_TIER_NORMAL, POLL_TIER_SLOW)

DEFAULT_POLL_TIER = POLL_TIER_NORMAL

# 各档位在 SystemSettings 里对应的 key
POLL_TIER_INTERVAL_KEYS = {
    POLL_TIER_FAST: "fetch_interval_seconds_fast",
    POLL_TIER_NORMAL: "fetch_interval_seconds_normal",
    POLL_TIER_SLOW: "fetch_interval_seconds_slow",
}

# 兼容旧的单一全局间隔
LEGACY_INTERVAL_KEY = "fetch_interval_seconds"

DEFAULT_POLL_TIER_INTERVALS = {
    POLL_TIER_FAST: 15,
    POLL_TIER_NORMAL: 60,
    POLL_TIER_SLOW: 60,
}

# 单档间隔的下限 —— 与 admin 页面的校验保持一致。
# 这里不是"技术上必须 10 秒"，只是页面上随手写的旧值。真正的约束是
# 一轮的墙钟时间和 Lark 的 QPS，页面会显示每档实测耗时来兜底。
MIN_INTERVAL_SECONDS = 3


def normalize_poll_tier(value):
    """把任意输入规整成合法档位;未知值落到 normal。

    档位写错时不应该让频道停止采集,最多是时效差一点。
    """
    if not isinstance(value, str):
        return DEFAULT_POLL_TIER
    trimmed = value.strip().lower()
    return trimmed if trimmed in POLL_TIERS else DEFAULT_POLL_TIER


def task_poll_tier(task):
    """从一个 task 配置项里取档位。"""
    if not isinstance(task, dict):
        return DEFAULT_POLL_TIER
    return normalize_poll_tier(task.get("poll_tier"))


def resolve_poll_tier_intervals(settings):
    """解出各档间隔。

    settings 接受两种形状：
      - 按档位名:   {"fast": 15, "normal": 60, "slow": 300}   （接口的 fetch_intervals）
      - 按设置 key: {"fetch_interval_seconds_fast": 15, ...} （扁平的 SystemSettings）

    规则:档位自己的值优先 -> 回落到旧的 fetch_interval_seconds ->
    再回落到该档位的默认值。小于 1 的值一律当作无效。
    """
    settings = settings if isinstance(settings, dict) else {}

    legacy_raw = settings.get(LEGACY_INTERVAL_KEY)
    try:
        legacy = int(legacy_raw)
    except (TypeError, ValueError):
        legacy = 0
    legacy_value = legacy if legacy > 0 else None

    resolved = {}
    for tier in POLL_TIERS:
        raw = settings.get(tier)
        if raw is None:
            raw = settings.get(POLL_TIER_INTERVAL_KEYS[tier])
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            resolved[tier] = value
        elif legacy_value is not None:
            resolved[tier] = legacy_value
        else:
            resolved[tier] = DEFAULT_POLL_TIER_INTERVALS[tier]
    return resolved


def count_tasks_by_tier(tasks):
    """统计各档位的 task 数量(只数启用的)。"""
    counts = {tier: 0 for tier in POLL_TIERS}
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        if not task.get("enable", True):
            continue
        counts[task_poll_tier(task)] += 1
    return counts
