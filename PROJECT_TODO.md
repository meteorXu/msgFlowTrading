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
3. `DONE` Align the paper-trading Prisma schema and migration: `PaperOrder` declares `@@unique([signalId, code, side])` and `20261126000000_paper_trading_consistency` creates `PaperOrder_signalId_code_side_key` on the same columns. `prisma validate` passes with the current schema. Fresh-database replay remains part of item 11.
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
14. `DONE` Fix `/recap` content invisible on PC while mobile worked. The earlier SSR change (`380fae7`) was reverted on 2026-11-28: it did not fix this page, and its main benefit (non-JS renderers seeing content) does not hold for tooling that reads Next.js `?_rsc=` client-side-navigation prefetches — those return the page shell by design on every route. Kept from that work: the 30 s request timeout on the recap fetch and the client-error reporter (`/api/client-error`), both independent of the rendering path. Production PC diagnosis on 2026-11-28 proved API, SSR HTML, report data, DOM, computed styles, and console were healthy: the real blocker was the off-screen portrait share card, positioned with `md:left-[-9999px]`, growing to about 11,424px wide and extending to x≈1,425px across a 1,440px viewport; it sat above the report and swallowed hit-testing. Fixed in Web `5c4fbd7` by anchoring both off-screen cards with `right-full` + `left-auto` + `pointer-events-none`, keeping them renderable for export while their right edge remains at or before the viewport left edge. Added regression tests and `docs/UI_LAYOUT_TROUBLESHOOTING.md`. Production marker verified as `5c4fbd76...`, container running, `/api/health` reported DB up, anonymous `/recap` returned the expected guarded 307 to login, and the user confirmed the live PC page renders correctly.
15. `DELEGATED` Add clear vertical rhythm between the `/channels` scorecard strip and adjacent card content without degrading the compact desktop density. Delegated to another agent on 2026-11-28; this workstream must not modify the protected `/channels` page.
16. `DELEGATED` Make investment-style values such as `短线游资` restrained metadata labels consistent with the existing channel-card visual system. Delegated to another agent on 2026-11-28.
17. `IN PROGRESS` Trace every layer behind the universal `/channels` `模拟盘样本不足` state (classification, signal persistence, orders/trades, score API, scheduler, and production data), then fix and verify real 30-day scores. Backend/data path remains in this workstream; `/channels` presentation and page edits are delegated to another agent.
18. `PENDING` Align the production pre-market schedule to `00:00`, `08:00`, and `09:30` Asia/Shanghai, with protected execution and failure-safe overlap.
19. `PENDING` Complete full historical-corpus classification acceptance using CSV state-machine parsing (not sampling or line splitting), reconcile ambiguous cases, and record auditable counts.
20. `PENDING` Refresh product copy for signal categories, paper trading, channel scores, and personal experience, then verify responsive rendering.
21. `PENDING` Verify production channel icons, a fixed-height scrolling icon picker with at least 100 additional choices, complete link-blacklist removal, and source-level image-placeholder removal.
22. `DONE` Add backup market sources for the `/recap` leaderboards: the production host reaches EastMoney `push2`/`push2delay` only intermittently (2026-11-27 — 200 from a workstation while the host got 502, then healthy again), so 主力净流入榜 and 成交额榜 went fully empty on 2026-11-25/26 (stored reports show `mainInflowTop`/`turnoverTop` = 0). Main source stays EastMoney `clist` (`f62`/`f6`); two independent fallbacks now back it up: 主力净流入 comes from EastMoney `datacenter-web`'s `RPT_DMSK_TS_STOCKNEW` (`PRIME_INFLOW`, same caliber as `f62` — verified identical for 2026-11-27: 中际旭创 3,769,285,632 on both; different host from `push2`, reachable from production), and 成交额 from Sina's `Market_Center.getHQNodeData` (`sort=amount`, same unit as `f6`). Both filters exclude 北交所 codes (4/8/920) to match the EastMoney `fs` universe. The source actually used is recorded in `snapshot.sources`. Verified with EastMoney simulated down: both boards return the same rows as the main source. Remaining, not in this item: the trading calendar still depends on `push2his` (unreachable), so trading-day detection degrades to a weekday approximation.
23. `DONE` Restore image-text OCR end to end: collector points straight at `api.minimax.cn` (no self-hosted proxy — it can be shut down at any time), MiniMax becomes the first provider lane (4–7 s/image versus 80+ s for the previous PaddleOCR-VL lane) with a circuit breaker, the never-scheduled orphan reconciliation now runs hourly, and one image's OCR result is propagated to every message referencing that image. Pending rows fell from 58,268 to ~12,500; 2026-11-27 OCR successes rose from 96 (by 08:32) to 2,368.
24. `PENDING` The other data-driven pages (`/intraday`, `/brief/today`, `/zhibojian`, `/dashboard`, `/summary`, `/digest`) also carry no content in their first HTML response — their data is fetched client-side. Before changing any of them, apply the four-way check from item 14 (data present / HTML returned / computed styles / element actually visible and hit-testable) and only act when the fourth one is what fails. Note that a tool reading Next.js client-side-navigation prefetches (`?_rsc=`) sees the page shell for every route by design; server rendering would not change that. Prefer the smallest change that explains all the evidence.

## Closed by user scope

- Historical OCR backlog refresh, historical OCR terminalization/outbox cleanup, and legacy OCR replay are not required.
- Historical repair of the 2026-10-27 image placeholder and the channel-wide historical ingest-gap audit are not required; source-level fixes remain.

## Release evidence log

- 2026-11-25: Trading `HEAD` was `100dd4e` and matched `origin/master`; Web `HEAD` was `ff65c4b`, with paper-trading/classification implementation still uncommitted.
- 2026-11-28: User delegated `/recap` (item 22) and the `/channels` scorecard-spacing/investment-style UI work (items 15-16) to another agent. This workstream retains item 17's backend/data tracing but must not edit the protected `/channels` page. Verified clean release baselines: Trading `HEAD=9644de1`, Web `HEAD=98dba97`, both matching `origin/master`.
- 2026-11-28: Web `5c4fbd76fcadd6390118b34f54592a996c289404` deployed with the `/recap` off-screen-card boundary fix. Production marker matched the pushed SHA; `msgflow-web` was running; `/api/health` returned `{status:ok,db:up}`; anonymous `/recap` returned the expected 307 guard; the user confirmed the live PC page now renders correctly.
- 2026-11-28: Item 3 source-level alignment confirmed: schema declares the composite `PaperOrder` uniqueness and migration `20261126000000_paper_trading_consistency` creates the matching unique index; `prisma validate` exit 0. Database replay is intentionally deferred to item 11.
