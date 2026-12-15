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

10. `IN_PROGRESS` Rebuild the 2026-12-14 intraday session archive, which is still a 188-byte empty shell (`channels:[]`, `totalSignals:0`, `digest:null`) while the v15 ledger holds 101 buy / 58 sell rows for that window. Evidence: production readback 2026-12-15 of `ChannelSessionArchive` MD5 `032ebee0316b0765b6327254575b1c61`; verified targeted backup `/app/backups/intraday-archive-rebuild-20261215/pre_rebuild.dump` sha-256 `c4f2cd81e99e2d36514f73853015437293975c2bffb4d8d976f1c71d98e9a127` with `pg_restore --list` showing both tables; `SIGNAL_RULE_VERSION=2026-12-09.v15` is ready (96/96 channels) and `lastClosedSessionUtc` resolves to 2026-12-14, so the no-code call `/api/cron/channel-archive?kind=intraday` is the correct path. The 8 earlier attempts all failed with HTTP 500 `Unable to start a transaction in the given time` because the connection pool was saturated; item 1 is now closed, so the pool is no longer the blocker. Next: rerun the same call, then verify a non-empty payload and an unchanged plan MD5 `7f39747bb2792e60193b2940ffdfbe17`.

11. `VERIFY` Make manual file edits predictable in this Windows workspace after repeated failures caused by shell selection, nested quoting, PowerShell execution policy, and a broken `apply_patch` wrapper. Evidence: commands were sent through the Bash shell on Windows; quoted `node`/`npm` invocations were split into a single executable name; PowerShell `.ps1` execution was blocked; and the wrapper points to a missing `apply_patch`.exe. Next: document and verify one short, deterministic patch workflow using `git apply` plus `git diff --check`, and reference it from the repository agent instructions.

## Status summary

- `OPEN`: 3, 5, 6, 7, 8.
- `VERIFY`: 4, 11.
- `IN_PROGRESS`: 10.
- `DONE`: 1, 2, 9.
- `BLOCKED`: none.
- Historical items retained: 0.
