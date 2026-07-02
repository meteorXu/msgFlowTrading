#!/usr/bin/env python3
"""
stock_temperature.py - 使用 AkShare 获取 A 股市场温度并推送到 msgflowweb
"""
import sys
import os
import json
import time
import argparse
import requests
from datetime import datetime

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
sys.stderr.reconfigure(encoding='utf-8', errors='replace')

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "sync_config.json")
_HTTP = requests.Session()
_HTTP.mount("http://", requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=16))
_HTTP.mount("https://", requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=16))
SINA_HQ_URL = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
SINA_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://finance.sina.com.cn",
}
SINA_PAGE_SIZE = 100
SINA_MAX_PAGES = 60
SINA_PAGE_RETRIES = 3
SINA_MIN_STOCKS = 4500


def score01(value, min_value, max_value):
    if max_value <= min_value:
        return 0
    return max(0, min(1, (value - min_value) / (max_value - min_value)))


def average(values):
    return sum(values) / len(values) if values else None


def median(values):
    if not values:
        return None
    sorted_values = sorted(values)
    mid = len(sorted_values) // 2
    if len(sorted_values) % 2 == 0:
        return (sorted_values[mid - 1] + sorted_values[mid]) / 2
    return sorted_values[mid]


def compute_market_temperature(*, up_count, down_count, flat_count, changes, limit_up_non_st,
                               limit_down_non_st, strong_up_count, strong_down_count,
                               seal_rate=None, fail_rate=None):
    total = up_count + down_count + flat_count
    up_ratio = up_count / total if total > 0 else 0.5
    market_median = median(changes)
    average_change = average(changes)
    strong_balance = ((strong_up_count - strong_down_count) / total) if total > 0 else 0
    breadth_score = score01(up_ratio, 0.25, 0.65)
    median_score = 0.5 if market_median is None else score01(market_median, -2.5, 2.5)
    average_score = 0.5 if average_change is None else score01(average_change, -2, 2)
    strong_spread_score = score01(strong_balance, -0.08, 0.08)
    downside_pressure_score = 1 - score01(limit_down_non_st, 0, 60)
    short_term_score = round((
        score01(limit_up_non_st, 5, 100) * 0.35 +
        (0.5 if seal_rate is None else score01(seal_rate, 40, 85)) * 0.35 +
        (0.5 if fail_rate is None else (1 - score01(fail_rate, 15, 55))) * 0.2 +
        (1 - score01(limit_down_non_st, 0, 60)) * 0.1
    ) * 100, 1)
    components = [
        (breadth_score, 34),
        (median_score, 30),
        (average_score, 12),
        (strong_spread_score, 12),
        (downside_pressure_score, 8),
        (short_term_score / 100, 4),
    ]
    total_weight = sum(weight for _, weight in components)
    temperature = round(sum(score * weight for score, weight in components) / total_weight * 100, 1)
    return {
        "temperature": temperature,
        "marketMedian": round(market_median, 1) if market_median is not None else None,
        "averageChangePercent": round(average_change, 1) if average_change is not None else None,
        "shortTermScore": short_term_score,
    }


def load_config():
    """加载配置文件"""
    try:
        with open(CONFIG_FILE, 'r', encoding='utf-8-sig') as f:
            return json.load(f)
    except Exception as e:
        print(f"[ERROR] Failed to load config: {e}")
        return None


def fetch_sina_page(page, retries=SINA_PAGE_RETRIES):
    """Fetch one Sina quote page with short retry/backoff."""
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            r = _HTTP.get(
                SINA_HQ_URL,
                params={
                    "page": page,
                    "num": SINA_PAGE_SIZE,
                    "sort": "changepercent",
                    "asc": 0,
                    "node": "hs_a",
                    "symbol": "",
                    "_s_r_a": "page",
                },
                timeout=(5, 20),
                headers=SINA_HEADERS,
            )
            if r.status_code != 200:
                last_error = f"HTTP {r.status_code}"
                raise RuntimeError(last_error)
            data = r.json()
            if not isinstance(data, list):
                last_error = f"unexpected_payload:{type(data).__name__}"
                raise RuntimeError(last_error)
            return data
        except Exception as e:
            last_error = str(e)
            if attempt < retries:
                wait = 0.8 * attempt
                print(f"[WARN] Sina page {page} attempt {attempt}/{retries} failed: {last_error}; retry in {wait:.1f}s")
                time.sleep(wait)
    print(f"[ERROR] Sina page {page} failed after {retries} attempts: {last_error}")
    return None


def get_stock_temperature_sina():
    """使用 Sina 批量行情 API 获取 A 股市场温度"""
    try:
        all_stocks = []
        for page in range(1, SINA_MAX_PAGES):
            data = fetch_sina_page(page)
            if data is None:
                return None
            if not data:
                break
            all_stocks.extend(data)
            if page % 10 == 0:
                print(f"[INFO] Sina page {page}: fetched {len(all_stocks)} so far...")
            # Stop if we got fewer than 100 (last page)
            if len(data) < SINA_PAGE_SIZE:
                break

        if not all_stocks:
            print("[WARN] No data from Sina API")
            return None
        if len(all_stocks) < SINA_MIN_STOCKS:
            print(f"[WARN] Sina API returned too few stocks: {len(all_stocks)} < {SINA_MIN_STOCKS}")
            return None

        changes = [float(s.get("changepercent", 0)) for s in all_stocks]
        up_count = sum(1 for pct_value in changes if pct_value > 0)
        down_count = sum(1 for pct_value in changes if pct_value < 0)
        flat_count = sum(1 for pct_value in changes if pct_value == 0)

        # 各区间统计
        pct = lambda s: float(s.get("changepercent", 0))
        def is_st(name):
            return "ST" in name or "*ST" in name or "S*ST" in name or "SST" in name

        # 涨跌区间（全部A股）
        bucket_ge20 = sum(1 for s in all_stocks if pct(s) >= 20)
        bucket_ge15 = sum(1 for s in all_stocks if pct(s) >= 15)
        bucket_ge10 = sum(1 for s in all_stocks if pct(s) >= 10)
        bucket_ge9 = sum(1 for s in all_stocks if pct(s) >= 9)
        bucket_ge8 = sum(1 for s in all_stocks if pct(s) >= 8)
        bucket_ge7 = sum(1 for s in all_stocks if pct(s) >= 7)
        bucket_ge6 = sum(1 for s in all_stocks if pct(s) >= 6)
        bucket_ge5 = sum(1 for s in all_stocks if pct(s) >= 5)
        bucket_ge4 = sum(1 for s in all_stocks if pct(s) >= 4)
        bucket_ge3 = sum(1 for s in all_stocks if pct(s) >= 3)
        bucket_ge2 = sum(1 for s in all_stocks if pct(s) >= 2)
        bucket_ge1 = sum(1 for s in all_stocks if pct(s) >= 1)
        bucket_gt0 = sum(1 for s in all_stocks if pct(s) > 0)
        bucket_eq0 = sum(1 for s in all_stocks if pct(s) == 0)
        bucket_lt0 = sum(1 for s in all_stocks if pct(s) < 0)
        bucket_le_neg1 = sum(1 for s in all_stocks if pct(s) <= -1)
        bucket_le_neg2 = sum(1 for s in all_stocks if pct(s) <= -2)
        bucket_le_neg3 = sum(1 for s in all_stocks if pct(s) <= -3)
        bucket_le_neg4 = sum(1 for s in all_stocks if pct(s) <= -4)
        bucket_le_neg5 = sum(1 for s in all_stocks if pct(s) <= -5)
        bucket_le_neg6 = sum(1 for s in all_stocks if pct(s) <= -6)
        bucket_le_neg7 = sum(1 for s in all_stocks if pct(s) <= -7)
        bucket_le_neg8 = sum(1 for s in all_stocks if pct(s) <= -8)
        bucket_le_neg9 = sum(1 for s in all_stocks if pct(s) <= -9)
        bucket_le_neg95 = sum(1 for s in all_stocks if pct(s) <= -9.5)
        bucket_le_neg10 = sum(1 for s in all_stocks if pct(s) <= -10)
        bucket_le_neg15 = sum(1 for s in all_stocks if pct(s) <= -15)
        bucket_le_neg20 = sum(1 for s in all_stocks if pct(s) <= -20)

        # 涨停/跌停（含ST不含ST）
        limit_up = sum(1 for s in all_stocks if pct(s) >= 9.5)
        limit_up_non_st = sum(1 for s in all_stocks if pct(s) >= 9.5 and not is_st(s.get("name", "")))
        limit_down = sum(1 for s in all_stocks if pct(s) <= -9.5)
        limit_down_non_st = sum(1 for s in all_stocks if pct(s) <= -9.5 and not is_st(s.get("name", "")))
        touched_limit_up = limit_up
        failed_limit_up = 0
        board_attempts = limit_up_non_st + failed_limit_up
        seal_rate = round(limit_up_non_st / board_attempts * 100, 1) if board_attempts > 0 else None
        fail_rate = round(failed_limit_up / board_attempts * 100, 1) if board_attempts > 0 else None

        total = len(all_stocks)
        computed = compute_market_temperature(
            up_count=up_count,
            down_count=down_count,
            flat_count=flat_count,
            changes=changes,
            limit_up_non_st=limit_up_non_st,
            limit_down_non_st=limit_down_non_st,
            strong_up_count=bucket_ge5,
            strong_down_count=bucket_le_neg5,
            seal_rate=seal_rate,
            fail_rate=fail_rate,
        )
        temperature = computed["temperature"]
        change_pct = 0  # Sina doesn't give index pct, use 0

        print(f"[INFO] Market data (Sina): up={up_count}, down={down_count}, flat={flat_count}, limit_up={limit_up}, limit_up_non_st={limit_up_non_st}, limit_down={limit_down}, limit_down_non_st={limit_down_non_st}, temp={temperature}")

        return {
            "upCount": up_count,
            "downCount": down_count,
            "flatCount": flat_count,
            "temperature": temperature,
            "changePercent": change_pct,
            "marketMedian": computed["marketMedian"],
            "averageChangePercent": computed["averageChangePercent"],
            "strongUpCount": bucket_ge5,
            "strongDownCount": bucket_le_neg5,
            "shortTermScore": computed["shortTermScore"],
            "source": "sina",
            "buckets": {
                "ge10": bucket_ge10,
                "ge9": bucket_ge9,
                "ge8": bucket_ge8,
                "ge7": bucket_ge7,
                "ge6": bucket_ge6,
                "ge5": bucket_ge5,
                "ge4": bucket_ge4,
                "ge3": bucket_ge3,
                "ge2": bucket_ge2,
                "ge1": bucket_ge1,
                "gt0": bucket_gt0,
                "eq0": bucket_eq0,
                "lt0": bucket_lt0,
                "leNeg1": bucket_le_neg1,
                "leNeg2": bucket_le_neg2,
                "leNeg3": bucket_le_neg3,
                "leNeg4": bucket_le_neg4,
                "leNeg5": bucket_le_neg5,
                "leNeg6": bucket_le_neg6,
                "leNeg7": bucket_le_neg7,
                "leNeg8": bucket_le_neg8,
                "leNeg9": bucket_le_neg9,
                "leNeg95": bucket_le_neg95,
                "leNeg10": bucket_le_neg10,
                "leNeg15": bucket_le_neg15,
                "leNeg20": bucket_le_neg20,
                "ge20": bucket_ge20,
                "ge15": bucket_ge15,
            },
            "limitUp": limit_up,
            "limitUpNonST": limit_up_non_st,
            "limitDown": limit_down,
            "limitDownNonST": limit_down_non_st,
            "touchedLimitUp": touched_limit_up,
            "failedLimitUp": failed_limit_up,
            "sealRate": seal_rate,
            "failRate": fail_rate,
            "timestamp": datetime.now().astimezone().isoformat(),
        }

    except Exception as e:
        print(f"[ERROR] Sina API failed: {e}")
        return None


def get_stock_temperature_akshare():
    """使用 AkShare Sina 数据源获取市场温度（备用方案）"""
    try:
        import akshare as ak

        df = ak.stock_zh_a_spot()

        if df is None or df.empty:
            print("[WARN] AkShare Sina source returned no data")
            return None

        up_count = 0
        down_count = 0
        flat_count = 0

        for _, row in df.iterrows():
            try:
                change_pct = float(row.get("涨跌幅", 0))
                if change_pct > 0:
                    up_count += 1
                elif change_pct < 0:
                    down_count += 1
                else:
                    flat_count += 1
            except (ValueError, TypeError):
                continue

        total = up_count + down_count + flat_count
        if total == 0:
            return None

        temperature = (up_count / total * 100) if total > 0 else 50
        temperature = max(0, min(100, round(temperature, 1)))

        print(f"[INFO] Market data (AkShare-Sina): up={up_count}, down={down_count}, flat={flat_count}, temp={temperature}")

        return {
            "upCount": up_count,
            "downCount": down_count,
            "flatCount": flat_count,
            "temperature": temperature,
            "changePercent": 0,
            "timestamp": datetime.now().astimezone().isoformat(),
            "source": "akshare_sina",
        }

    except ImportError:
        print("[ERROR] AkShare not installed")
        return None
    except Exception as e:
        print(f"[ERROR] AkShare failed: {e}")
        return None


def get_stock_temperature_yahoo():
    """使用 Yahoo Finance 获取美股/港股指数作为市场温度"""
    try:
        import yfinance as yf

        # 尝试获取恒生指数 (HSI)、上证指数相关ETF
        # 使用 003475.HK (沪深股ETF) 或 ^HSI (恒生)
        symbols = ["^HSI", "^GSPC", "^IXIC"]  # 恒生、道琼斯、纳斯达克
        index_data = {}

        for sym in symbols:
            try:
                ticker = yf.Ticker(sym)
                hist = ticker.history(period="1d", timeout=5)
                if not hist.empty:
                    last_price = hist['Close'].iloc[-1]
                    open_price = hist['Open'].iloc[-1] if 'Open' in hist.columns else last_price
                    change_pct = ((last_price - open_price) / open_price * 100) if open_price != 0 else 0
                    index_data[sym] = {
                        "lastPrice": round(float(last_price), 2),
                        "changePercent": round(float(change_pct), 2)
                    }
                    print(f"[INFO] {sym}: price={last_price:.2f}, change={change_pct:.2f}%")
            except Exception as e:
                print(f"[WARN] {sym} failed: {e}")
                continue

        if not index_data:
            print("[ERROR] No Yahoo Finance data retrieved")
            return None

        # 取道琼斯和纳斯达克的平均涨跌幅作为"温度"参考
        us_change = 0
        us_count = 0
        for sym in ["^GSPC", "^IXIC"]:
            if sym in index_data:
                us_change += index_data[sym]["changePercent"]
                us_count += 1

        if us_count > 0:
            avg_change = us_change / us_count
        else:
            avg_change = 0

        # 将涨跌转换为温度：50为中性，±2%对应±20度
        temperature = 50 + avg_change * 10
        temperature = max(0, min(100, temperature))

        # 用涨跌家数模拟：假设美国市场上涨家数多
        total = 5000
        up_count = int(total * (temperature / 100))
        down_count = total - up_count

        print(f"[INFO] Market data (Yahoo): temp={temperature:.1f}, avg_change={avg_change:.2f}%")

        return {
            "upCount": up_count,
            "downCount": down_count,
            "flatCount": 0,
            "temperature": round(temperature, 1),
            "changePercent": round(avg_change, 2),
            "timestamp": datetime.now().astimezone().isoformat(),
            "source": "yahoo"
        }

    except ImportError:
        print("[ERROR] yfinance not installed. Run: pip install yfinance")
        return None
    except Exception as e:
        print(f"[ERROR] Yahoo Finance failed: {e}")
        return None


def get_stock_temperature():
    """获取市场温度：优先 Sina 直连 API，备用 AkShare Sina，备用 Yahoo Finance"""
    # 优先：Sina 批量行情 API（直接 HTTP，不走 AkShare）
    data = get_stock_temperature_sina()
    if data:
        return data

    # 备用：AkShare Sina 数据源
    print("[INFO] Sina failed, trying AkShare Sina...")
    data = get_stock_temperature_akshare()
    if data:
        return data

    # 备用：Yahoo Finance
    print("[INFO] AkShare Sina failed, falling back to Yahoo Finance...")
    data = get_stock_temperature_yahoo()
    if data:
        return data

    return None


def fetch_from_msgflowweb(url, token):
    """从 msgflowweb GET 接口拉取市场温度数据"""
    try:
        resp = _HTTP.get(url, headers={
            "Authorization": f"Bearer {token}",
        }, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            print(f"[OK] Fetched from msgflowweb: temp={data.get('temperature')}°")
            return data
        else:
            print(f"[ERROR] Fetch failed: {resp.status_code} {resp.text}")
            return None
    except Exception as e:
        print(f"[ERROR] Fetch error: {e}")
        return None


def push_to_msgflowweb(data, url, token):
    """推送数据到 msgflowweb POST 接口"""
    try:
        resp = _HTTP.post(url, json=data, headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }, timeout=15)

        if resp.status_code == 200:
            print(f"[OK] Pushed to msgflowweb: temp={data.get('temperature')}°")
            return True
        else:
            print(f"[ERROR] Push failed: {resp.status_code} {resp.text}")
            return False
    except Exception as e:
        print(f"[ERROR] Push error: {e}")
        return False


def is_trading_hours():
    """检查当前是否在 A 股交易时间段（9:30-11:30, 13:00-15:00）"""
    now = datetime.now()
    weekday = now.weekday()
    if weekday >= 5:  # 0=Mon, 5=Sat, 6=Sun
        return False
    current_minutes = now.hour * 60 + now.minute
    morning_start = 9 * 60 + 30   # 9:30
    morning_end = 11 * 60 + 30    # 11:30
    afternoon_start = 13 * 60     # 13:00
    afternoon_end = 15 * 60       # 15:00
    return (morning_start <= current_minutes <= morning_end) or \
           (afternoon_start <= current_minutes <= afternoon_end)


def main(force=False):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] Stock temperature crawler starting..." + (" [FORCE]" if force else ""))

    if not force and not is_trading_hours():
        print("[INFO] Outside trading hours, skipping")
        return

    cfg = load_config()
    if not cfg:
        print("[ERROR] No config loaded")
        return

    stock_cfg = cfg.get("stock_temperature", {})
    enabled = stock_cfg.get("enabled", False)

    if not enabled:
        print("[INFO] Stock temperature crawler is disabled")
        return

    push_url = stock_cfg.get("push_url", "https://www.msgflow.vip/api/stock/temperature/push")
    fetch_url = stock_cfg.get("fetch_url", "https://www.msgflow.vip/api/stock/temperature")
    push_token = stock_cfg.get("push_token", cfg.get("msgflowweb_ingest_token", ""))
    fetch_mode = stock_cfg.get("fetch_mode", False)

    if not push_token:
        print("[ERROR] No push token configured")
        return

    if fetch_mode:
        # 方案A: 从 msgflowweb GET 接口拉取（供其他爬虫/服务器使用）
        data = fetch_from_msgflowweb(fetch_url, push_token)
        if data is None:
            print("[ERROR] Failed to fetch from msgflowweb")
            return
        # 重新 push 到 push_url（确保 msgflowweb 缓存最新）
        push_to_msgflowweb(data, push_url, push_token)
    else:
        # 原始方案: 用 AkShare/Yahoo 计算并推送
        data = get_stock_temperature()
        if data is None:
            print("[WARN] No data fetched, using fallback")
            data = {
                "upCount": 3000,
                "downCount": 1500,
                "flatCount": 500,
                "temperature": 55,
                "changePercent": 0.5,
                "timestamp": datetime.now().astimezone().isoformat(),
                "source": "fallback"
            }
        push_to_msgflowweb(data, push_url, push_token)

    print(f"[{datetime.now().strftime('%H:%M:%S')}] Done")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="A股温度计爬虫")
    parser.add_argument("--force", action="store_true", help="跳过交易时间段检查，立即执行一次")
    args = parser.parse_args()
    main(force=args.force)
