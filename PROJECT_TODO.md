# Project Work Queue

Last reviewed: 2026-12-15 (Asia/Shanghai)

This is the single acceptance queue for `E:\msgflow\msgFlowWeb` and
`E:\msgflow\msgflowtrading`. Historical `DONE` and `HISTORICAL` records were
cleared once on 2026-12-15 at the user's direction. The queue below is the new
baseline and contains only work that still requires action or verification.

## Task intake and completion contract

1. **Register before acting.** On every user request, before investigation,
   code changes, deployment, cleanup, or tests, add a uniquely numbered item
   here or name the existing item that covers the request. If no item exists,
   stop and register it first.
2. **One item, four fields.** Every item states its objective, status, evidence,
   and `Next:` action or `Blocked by:` reason. Valid statuses are `OPEN`,
   `IN_PROGRESS`, `VERIFY`, `BLOCKED`, and `DONE`. Historical markers are not
   accepted in the new queue.
3. **No evidence, no `DONE`.** `DONE` requires reproducible evidence such as a
   commit and test result, production readback, command output, or a dated
   audit file. A push, an assumption, or an unsupported statement is not enough.
4. **Update while working.** Set an item to `IN_PROGRESS` before acting. Use
   `VERIFY` when implementation is complete but proof is still outstanding.
   Mark `DONE` only after the evidence is present.
5. **Report from the ledger.** Every progress or final reply must state the
   current item, completed items, every remaining item, and the next action.
6. **Separate incidents.** A production incident discovered during another task
   gets its own numbered item and must not be hidden inside the original item.
7. **Run the gate.** Before ending work or deploying, run
   `python scripts/verify_project_todo.py PROJECT_TODO.md --max-age-days 7`.
   A non-zero result blocks completion and release.

## Current queue

1. `DONE` P0 production incident: the Web container's Prisma connection pool was saturated by concurrent `MessageImage` queries inside ingest transactions; `/api/health` intermittently timed out and Actions verification failed. Evidence: commits `89c3604` (bounded short transactions instead of one ingest-wide interactive transaction), `223a305` (content transforms recomputed against the row read inside the running transaction, with one retry when the optimistic `content = previousContent` guard loses a concurrent write race, plus `tests/business/ingest-content-update.test.ts`), and `db58006` (release pipeline). Production readback 2026-12-15 18:51-18:58 CST after the deploy of `db58006`: `/app/msgFlowWeb/.deployed_commit` = `/app/msgFlowWeb/.deployed_verified` = `db580066f25ab73b368a94f17304112c7b12ffd1`, the running source carries `MESSAGE_WRITE_BATCH_SIZE`, `CONTENT_UPDATE_MAX_ATTEMPTS` and `findUnclassifiedMessageIds`, the container is healthy, `/api/health` returns 200 with 1-4ms latency on both `127.0.0.1:3000` and `https://www.msgflow.vip`, `pg_stat_activity` shows 0 `idle in transaction` and 0 `MessageImage` queries running longer than 5 seconds, the app log has 0 `Timed out fetching a new connection` since the deploy, 11 ingest requests completed with 0 failures across a 4-minute live-ingest watch, and the 18:54 paper drain returned `{"ok":true,"drain":true,"claimed":10,"completed":10,"failed":0}`. Next: none.

2. `DONE` Release marker and verification are not closed for the Web deployment: the running image contained newer code than `.deployed_commit` recorded. Evidence: root cause on 2026-12-15 was two independent CI failures after run 239 (`14bff27`, the last green run). Runs 240/241 (`9aa0695`, `21a751b`) deployed successfully but their `Verify Web` step ended with `curl /api/health` returning 503 while the Prisma pool was saturated, and `.deployed_commit` was written as the last line of that verify script, so a failed assertion left the marker on the previous SHA while the new release was live. Runs 242-244 (`c1b824a`, `89c3604`, `223a305`) never reached the deploy job because `actions/checkout` of the private ledger repo `meteorXu/msgFlowTrading` used the default `GITHUB_TOKEN`, which is scoped to `msgFlowWeb`, failing with `fatal: repository 'https://github.com/meteorXu/msgFlowTrading/' not found`. Fix in commit `db58006`: the ledger checkout passes `token: ${{ secrets.LEDGER_REPO_TOKEN }}` (repository secret created 2026-12-15 through the encrypted-value API), the deploy step writes `.deployed_commit` once the running container is confirmed to use the image that was just loaded, and the verify step asserts that marker and writes `.deployed_verified` separately, with an `ERR` trap naming the failing line. Verified 2026-12-15 18:51 CST: GitHub run `49521569175` for `db58006` completed with `Gate` success and `Deploy` success; on the server `.deployed_commit` was written at 18:51:06 and `.deployed_verified` at 18:51:09, proving the two markers are now produced by different stages. Next: none.

3. `OPEN` Restore the missing human `SignalOverride` overlay for archived intraday review. Evidence: `src/lib/channel-archive.ts` `readArchivedIntradayFor()` only calls `filterArchivedIntraday()` and has no `SignalOverride`/`readOverrides` path, while `readArchivedPlanFor()` already applies overrides. Next: align archived intraday review with plan semantics and add regression coverage.

4. `VERIFY` Re-verify the 2026-12-14 and 2026-12-15 `/intraday` recovery after the archive trust gate and UTC wall-clock fixes. Evidence: commits `14bff27` and `9aa0695` exist; the latest production incident remains open because the container/pool problem blocks trustworthy archive generation and readback. Next: confirm a trusted non-empty session archive, digest snapshot, and day-specific lookback once the pool incident is resolved.

5. `OPEN` Confirm the remaining 2026-12-13 user-table cascade recovery gaps: `PointsHistory` and `PageEvent` may have missing date ranges, and the incident report/scripts do not yet prove those tables are complete. Evidence: `docs/PRODUCTION_USER_DELETION_2026-12-13.md` documents the cascade loss and says the listed recovery snapshots must be checked against `PointsHistory` and `PageEvent`. Next: compare dated snapshots/backups, record exact restored and unrecoverable ranges, and update the incident record.

6. `OPEN` Complete the pending SignalClassification performance work: vertical cold/hot split for `contextJson`, timing/SQL/cache-hit observability in `signal-ledger-read.ts` and `intraday-signals.ts`, and an execution-plan check for the `MessageImage.ocrStatus='success'` path. Evidence: `docs/PERFORMANCE_AUDIT_2026-12-13.md` lists these as deliberately deferred pending independent production measurement. Next: collect fresh `EXPLAIN (ANALYZE, BUFFERS)` and read-path timings, then implement only the proven split/index changes with backup and readback.

7. `OPEN` Remove the remaining paper-desk rebuild N+1 round trips and stale-version cleanup risk, then verify incremental rebuild behavior. Evidence: `docs/PERFORMANCE_AUDIT_2026-12-13.md` records that `PaperNav` and other rebuild stages were partially batched, while `PaperSignal` stale-version cleanup and the remaining per-row loops need a production-shaped replay. Next: add a scoped regression, run a channel-level replay, and verify zero duplicate/stale paper rows.

8. `OPEN` Complete the performance operations batch that remains after the P0 pool fix: runtime-stats write throttling/batching, `/intraday` afterCursor incremental refresh, brief/intraday query de-duplication and parallel reads, and wordcloud/paper source-watermark skips. Evidence: the performance review items remain open; no production readback has been recorded for these paths after 2026-12-15. Next: implement and measure one item at a time, recording results in this ledger.

9. `DONE` Make the TODO intake contract enforceable across the workspace: add the missing root `AGENTS.md`, update both repository entry files, require one clarifying question only when needed before execution, and gate commits/releases with a runnable validator. Evidence: root, Trading, and Web `AGENTS.md` rules added; `scripts/verify_project_todo.py` plus 7 passing unit tests; both repositories use `.githooks` and passed `pre-commit`; Trading CI, Web gate/deploy, and Web `verify-release.sh` run the ledger gate; Web CI removes the temporary ledger checkout and `.dockerignore`/rsync exclude `workspace` to prevent deployment contamination; 2026-12-15 validation reports `9 items, 9 active`. Next: retain this gate and update the ledger before every future request.

10. `IN_PROGRESS` Rebuild the 2026-12-14 intraday session archive, which is still a 188-byte empty shell (`channels:[]`, `totalSignals:0`, `digest:null`) while the v15 ledger holds 2366 classified rows (226 buy/sell) for that window. Two root causes blocked every session archive since 2026-12-14 09:43 and both had to be fixed before the archive could be rebuilt. (a) The ledger coverage query in `src/lib/signal-ledger-read.ts` carried one extra closing parenthesis in its `failedTaskCount` subquery, so `getIntradaySignalsForTradingDate(..., { includeCoverage: true })` always failed with `Invalid prisma.$queryRaw() invocation ... syntax error at or near ")"`. Both archive paths use `includeCoverage: true`, so the 09:40 plan archive and the 15:05 intraday archive both died with a 500, and the cron route swallowed the error into a bare `{"ok":false,...}` response with nothing in the logs. (b) The trading calendar had no working provider: eastmoney is unreachable from the production host, the tencent `fqkline/get` endpoint answers `{"code":0,"msg":"param error"}` and the sina `quotes.sina.cn` endpoint answers `null`, so `lastClosedSessionUtc` returned null and both archives skipped themselves with `archive_skipped_calendar_unavailable`. Evidence: commit `820d466` closes the parenthesis and adds `tests/business/signal-ledger-sql.test.ts`, which asserts that every hand-written raw query in the ledger libraries has balanced parentheses (the pre-fix file has exactly one unbalanced query); the corrected query was replayed against the production database and returns `sourceCount=2266, classifiedCount=2266, pendingTaskCount=0, failedTaskCount=0` for the 2026-12-14 window, which satisfies the archive trust gate. Commit `9bcd483` replaces the calendar endpoints with ones measured from the production host on 2026-12-15 (`web.ifzq.gtimg.cn/appstock/app/kline/kline?param=sh000001,day,,,640` returns 640 sessions ending 2026-12-15; `money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?...&datalen=5000` returns 5000 sessions ending 2026-12-15) and adds a static endpoint assertion plus a live test that fails when no provider returns parseable trading days. Backups before any write: `/app/backups/intraday-archive-rebuild-20261215b/archive_rows.sql` sha-256 `48b97b4b5b31f958710718142434c4ad37f95684afec13cb89215d65af0bbfa4` and `intraday_digest_keys.tsv` sha-256 `54987dac3e779a4e11e3b3e6f88121da9b08cb48d99ae359f5f074c4ed1645ba`; the 2026-12-14 intraday digest snapshot (10 per-channel records with `sessionDate=2026-12-14`) is still in `SystemSettings` and must be embedded before today's digest cron overwrites those per-channel keys. Next: deploy `9bcd483`, then backfill 2026-12-14 first (`/api/cron/channel-archive?kind=intraday&date=2026-12-14`, the backfill keeps the realtime snapshot so the run stays idempotent), then archive the current session (`/api/cron/channel-archive?kind=intraday`, which also refreshes today's digest), and verify both archive payloads plus the plan MD5 `7f39747bb2792e60193b2940ffdfbe17`.

11. `VERIFY` Make manual file edits predictable in this Windows workspace after repeated failures caused by shell selection, nested quoting, PowerShell execution policy, and a broken `apply_patch` wrapper. Evidence: commands were sent through the Bash shell on Windows; quoted `node`/`npm` invocations were split into a single executable name; PowerShell `.ps1` execution was blocked; and the wrapper points to a missing `apply_patch`.exe. Next: document and verify one short, deterministic patch workflow using `git apply` plus `git diff --check`, and reference it from the repository agent instructions.

## Status summary

- `OPEN`: 3, 5, 6, 7, 8.
- `VERIFY`: 4, 11.
- `IN_PROGRESS`: 10.
- `DONE`: 1, 2, 9.
- `BLOCKED`: none.
- Historical items retained: 0.
