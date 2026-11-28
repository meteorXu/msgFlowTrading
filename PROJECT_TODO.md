# Project Work Queue

Last reviewed: 2026-11-28 (Asia/Shanghai)

This is the single acceptance queue. Every item has one stable number. Update the
status here as soon as an item is completed; `DONE` requires the evidence named
in the item, while `CODE PUSHED` alone is not production verification.

Authorization: the user has authorized local edits, commits, pushes, deployment,
and non-destructive production verification. Historical OCR processing remains
closed by user scope.

## Current queue

1. `DONE` Establish a clean release baseline: audit local Trading/Web worktrees against remotes and exclude generated probes/backups from release staging.
2. `DONE` Replace the duplicated historical queue with uniquely numbered acceptance items.
3. `PENDING` Align the paper-trading Prisma schema and migration: add `PaperOrder(signalId, code, side)` uniqueness and prove both definitions agree.
4. `PENDING` Anchor paper trades to `Message.ingestedAt` (with archived fallback where available), never publication time; missing/invalid anchors must produce visible `rejected_no_anchor`.
5. `PENDING` Implement/test durable paper-trading orchestration: consume the classification ledger and overrides, persist signals/orders, update positions/cash/NAV, calculate scores, and reconcile orphan sells.
6. `PENDING` Add a protected paper-trading cron route with resumable increments and a 90-day backfill without duplicate signals/orders.
7. `PENDING` Expose per-channel performance API and a trailing 30-day scorecard on the channel introduction page; require at least 10 trades.
8. `PENDING` Aggregate `experience` classifications into channel descriptions while preserving traceable source messages.
9. `PENDING` Resolve trustworthy minute OHLC/limit-lock handling; record explicit unverifiable/rejection state instead of treating one price as OHLC.
10. `PENDING` Update product copy for signal categories, paper trading, scorecards, and personal experience; verify responsive rendering.
11. `PENDING` Run migration replay, Web TypeScript/lint/business tests/build, and Trading regression; fix the timezone-sensitive stock-temperature test if still present.
12. `PENDING` Run full-corpus classification/reconciliation and 90-day paper-trading backfill in production with count/failure verification.
13. `PENDING` Commit only intended source/tests/migrations/docs, push and deploy Trading/Web, then verify commit SHAs, runtime paths, migrations, services, APIs, and representative production data/pages.
14. `DONE` Fix `/recap` rendering blank on desktop while mobile has data. **Root cause: a covering overlay, not missing data.** `ShareableCardView` moved the portrait share card off-screen with `md:fixed md:left-[-9999px] md:top-0`; the negative offset moves only the element's LEFT edge, while the report's tables inflate the fixed container's intrinsic width to ~11,424px, so its RIGHT edge returns to ~1,425px and it covers the whole 1,440px PC viewport. The desktop content was in the DOM the whole time, hidden under that layer; mobile does not apply `md:fixed`, so it was unaffected. Fixed by pinning the element's right edge instead of guessing a pixel distance (`md:fixed md:right-full md:left-auto md:top-0 md:pointer-events-none`), so the whole rectangle stays outside the viewport no matter how wide the content grows; `display:none`/`visibility:hidden` are not usable because `html-to-image` still has to render the node. See `docs/UI_LAYOUT_TROUBLESHOOTING.md` for the full diagnosis and the regression checklist. Also fixed along the way: the `width(-1)/height(-1)` Recharts warning came from the workbench/home market-temperature chart (the only Recharts usage; the recap route does not load that chunk), whose wrapper `h-40 min-w-0 flex-1` let `flex-basis: 0` compute the height to 0 on desktop — it now has a definite height plus `minWidth={0}`. `/recap` was additionally converted to server rendering (`lib/recap-report.ts` + an async server page, shared loader with the API): the report now reaches the first HTML response (12,329 → 45,867 bytes), which is an independent improvement, not the fix for the blank page. **Lesson (the check that was missed):** before blaming the API or the SSR path, separate four things — data present, HTML returned, computed styles normal, element actually visible and hit-testable. The first three were verified and correct; only the fourth failed. Off-screen elements must be checked with the full rectangle (`right <= 0`), not just `x < 0`, and confirmed with `document.elementsFromPoint()` on a heading's centre.
15. `DELEGATED` Add clear vertical rhythm between the `/channels` scorecard strip and adjacent card content without degrading the compact desktop density. Delegated to another agent on 2026-11-28; this workstream must not modify the protected `/channels` page.
16. `DELEGATED` Make investment-style values such as `短线游资` restrained metadata labels consistent with the existing channel-card visual system. Delegated to another agent on 2026-11-28.
17. `IN PROGRESS` Trace every layer behind the universal `/channels` `模拟盘样本不足` state (classification, signal persistence, orders/trades, score API, scheduler, and production data), then fix and verify real 30-day scores. Backend/data path remains in this workstream; `/channels` presentation and page edits are delegated to another agent.
18. `PENDING` Align the production pre-market schedule to `00:00`, `08:00`, and `09:30` Asia/Shanghai, with protected execution and failure-safe overlap.
19. `PENDING` Complete full historical-corpus classification acceptance using CSV state-machine parsing (not sampling or line splitting), reconcile ambiguous cases, and record auditable counts.
20. `PENDING` Refresh product copy for signal categories, paper trading, channel scores, and personal experience, then verify responsive rendering.
21. `PENDING` Verify production channel icons, a fixed-height scrolling icon picker with at least 100 additional choices, complete link-blacklist removal, and source-level image-placeholder removal.
22. `DONE` Add backup market sources for the `/recap` leaderboards: the production host reaches EastMoney `push2`/`push2delay` only intermittently (2026-11-27 — 200 from a workstation while the host got 502, then healthy again), so 主力净流入榜 and 成交额榜 went fully empty on 2026-11-25/26 (stored reports show `mainInflowTop`/`turnoverTop` = 0). Main source stays EastMoney `clist` (`f62`/`f6`); two independent fallbacks now back it up: 主力净流入 comes from EastMoney `datacenter-web`'s `RPT_DMSK_TS_STOCKNEW` (`PRIME_INFLOW`, same caliber as `f62` — verified identical for 2026-11-27: 中际旭创 3,769,285,632 on both; different host from `push2`, reachable from production), and 成交额 from Sina's `Market_Center.getHQNodeData` (`sort=amount`, same unit as `f6`). Both filters exclude 北交所 codes (4/8/920) to match the EastMoney `fs` universe. The source actually used is recorded in `snapshot.sources`. Verified with EastMoney simulated down: both boards return the same rows as the main source. Remaining, not in this item: the trading calendar still depends on `push2his` (unreachable), so trading-day detection degrades to a weekday approximation.
23. `DONE` Restore image-text OCR end to end: collector points straight at `api.minimax.cn` (no self-hosted proxy — it can be shut down at any time), MiniMax becomes the first provider lane (4–7 s/image versus 80+ s for the previous PaddleOCR-VL lane) with a circuit breaker, the never-scheduled orphan reconciliation now runs hourly, and one image's OCR result is propagated to every message referencing that image. Pending rows fell from 58,268 to ~12,500; 2026-11-27 OCR successes rose from 96 (by 08:32) to 2,368.
24. `PENDING` Apply the same server-rendering treatment to the other data-driven pages that still fetch their content client-side (`/intraday`, `/brief/today`, `/zhibojian`, `/dashboard`, `/summary`, `/digest`): their first HTML response carries no content, so headless browsers, screenshot tools and crawlers see empty pages. The recap page was converted first (item 14) — evaluate each page on whether its data is already available server-side, and server-render it when it is.

## Closed by user scope

- Historical OCR backlog refresh, historical OCR terminalization/outbox cleanup, and legacy OCR replay are not required.
- Historical repair of the 2026-10-27 image placeholder and the channel-wide historical ingest-gap audit are not required; source-level fixes remain.

## Release evidence log

- 2026-11-25: Trading `HEAD` was `100dd4e` and matched `origin/master`; Web `HEAD` was `ff65c4b`, with paper-trading/classification implementation still uncommitted.
- 2026-11-28: User delegated `/recap` (item 22) and the `/channels` scorecard-spacing/investment-style UI work (items 15-16) to another agent. This workstream retains item 17's backend/data tracing but must not edit the protected `/channels` page. Verified clean release baselines: Trading `HEAD=9644de1`, Web `HEAD=98dba97`, both matching `origin/master`.
