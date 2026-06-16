"""
ocr_backlog_repaddle.py - 把"待补 OCR backlog"重新导向 Paddle 主路。

背景:OCR 路由按 outbox 条目的 attempts 分流——
  attempts==0 → Paddle 主路;attempts>=1 → MiniMax 兜底(只兜底,不走 Paddle)。
MiniMax 额度耗尽期间累积的 backlog 会带上 attempts>=1,从而一直卡在 MiniMax。
本脚本把这些条目的 attempts 重置为 0,使其在下一轮 worker 周期重新走 Paddle;
小图会被 Paddle 快速清掉,超大/长图仍会被引擎的预判规则转回 MiniMax。

后续流程不变:Paddle 成功 → _ingest_to_msgflowweb(入库)+ "[补]" 卡片推送。
这些消息当初入队前就已过 filter_content/clean_text,所以"过滤后推送"天然满足。

特性:
- 原子写(tmp + replace),并先备份 .bak.repaddle.<ts>
- 幂等、可重复运行(MiniMax 再次断额度时可再用)
- --dry-run 只看不改;--max-attempts N 只重置 attempts 在 [1, N] 的条目(默认不限)

用法:
  python ocr_backlog_repaddle.py --dry-run
  python ocr_backlog_repaddle.py
  python ocr_backlog_repaddle.py --max-attempts 20
"""
import argparse
import glob
import json
import os
import time
from pathlib import Path

BASE = Path(__file__).parent.resolve()
STATE = BASE / "tmp_state"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-attempts", type=int, default=0,
                    help="只重置 attempts 在 [1, N] 的条目;0=不限(默认)")
    args = ap.parse_args()

    stamp = time.strftime("%Y%m%d_%H%M%S")
    total_files = total_reset = 0
    for fpath in sorted(glob.glob(str(STATE / "ocr_retry_outbox_*.json"))):
        try:
            original_text = Path(fpath).read_text(encoding="utf-8-sig")
            entries = json.loads(original_text)
        except Exception as exc:
            print(f"  skip {os.path.basename(fpath)}: {exc}")
            continue
        if not isinstance(entries, list) or not entries:
            continue

        reset_here = 0
        for e in entries:
            a = int(e.get("attempts") or 0)
            if a >= 1 and (args.max_attempts == 0 or a <= args.max_attempts):
                if not args.dry_run:
                    e["attempts"] = 0
                reset_here += 1

        if reset_here:
            total_files += 1
            total_reset += reset_here
            chan = os.path.basename(fpath).replace("ocr_retry_outbox_", "").replace(".json", "")
            print(f"  {'[dry]' if args.dry_run else '[reset]'} {chan[:24]}: "
                  f"{reset_here} 条 attempts>=1 -> 0")
            if not args.dry_run:
                # 先备份原始内容(用于回滚),再原子写入重置后内容
                bak = Path(fpath).with_suffix(f".json.bak.repaddle.{stamp}")
                bak.write_text(original_text, encoding="utf-8")
                tmp = Path(fpath).with_suffix(f".json.{os.getpid()}.tmp")
                tmp.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
                tmp.replace(fpath)

    verb = "将重置" if args.dry_run else "已重置"
    print(f"\n{verb} {total_reset} 条(跨 {total_files} 个频道)的 attempts -> 0,下一轮 worker 走 Paddle。")
    if args.dry_run:
        print("(dry-run,未改动。去掉 --dry-run 实际执行)")


if __name__ == "__main__":
    main()
