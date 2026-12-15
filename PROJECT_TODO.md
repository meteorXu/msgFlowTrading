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

1. `VERIFY` P0 production incident: the Web container's Prisma connection pool is saturated by concurrent `MessageImage` queries inside ingest transactions; `/api/health` intermittently times out and Actions verification can fail. Evidence: commit `89c3604` (`fix(ingest): bound database work outside long transaction`, 623 insertions / 261 deletions in `src/lib/ingest-service.ts`) replaces the single ingest-wide interactive transaction with bounded short transactions: message upsert 500 rows per transaction, content updates as one `UPDATE ... FROM (VALUES ...)` statement per 500 rows, image upsert 100 rows per transaction, sibling image propagation 50 image keys x 500 rows per transaction with paged termination, links 100 rows per transaction, and `INGEST_TRANSACTION_MAX_WAIT_MS` / `INGEST_TRANSACTION_TIMEOUT_MS` (default 15s) bounding every transaction. Classification enqueue now runs inside the same short transaction as the write it describes (transactional outbox) plus a `findUnclassifiedMessageIds` backfill, so splitting the transaction cannot lose classification work. Commit `223a305` (`fix(ingest): recompute content updates that lose a concurrent write race`) closes a regression the split would otherwise introduce: content transforms are now computed against the row read inside the running transaction instead of a value cached by an earlier transaction, and the optimistic `content = previousContent` guard is retried once so a lost race recomputes the new content instead of silently dropping OCR text; regression coverage added in `tests/business/ingest-content-update.test.ts`. Verification on 2026-12-15: `tsc --noEmit` clean, `eslint src/lib/ingest-service.ts tests/business/ingest-content-update.test.ts` clean, `node --test tests/business/ingest-service.test.ts tests/business/ocr-ledger-propagation.test.ts tests/business/ingest-content-update.test.ts` 32/32 pass, `git diff --check` clean. Production readback before deployment: `89c3604` and `223a305` are pushed to `origin/master`, the running container still serves the pre-split code (`/app/msgFlowWeb/src/lib/ingest-service.ts` has no `CONTENT_UPDATE_MAX_ATTEMPTS`), `.deployed_commit` still reads `14bff27`, the host has 570MB available memory with 2GB swap in use, and the 2026-12-15 deploys at 11:17 and 12:04 replaced the source but never updated the release marker, which is item 2. Next: wait for the CI deploy of `223a305`, then read back production `/api/health`, the deployed marker, Prisma pool wait time, and `MessageImage` query duration under real ingest.

2. `VERIFY` Release marker and verification are not closed for the Web deployment: the running image contains newer code than `.deployed_commit` records. Root cause found on 2026-12-15: CI has been failing since run 239 (`14bff27`, the last green run) for two independent reasons. (a) Runs 240 and 241 (`9aa0695`, `21a751b`) passed the gate and did deploy, but the `Verify Web` step ended with `curl /api/health` returning 503 because the Prisma pool was saturated, and `.deployed_commit` was written as the last line of that verify script, so a failed assertion left the marker on the previous SHA while the new release was already live. (b) Runs 242-244 (`c1b824a`, `89c3604`, `223a305`) never reached the deploy job at all: `actions/checkout` of the private ledger repo `meteorXu/msgFlowTrading` used the default `GITHUB_TOKEN`, which is scoped to `msgFlowWeb`, so the checkout failed with `fatal: repository 'https://github.com/meteorXu/msgFlowTrading/' not found`. Evidence: run log for 49519294424 step 4 carries that fatal error, run log for 49459115788 shows the container healthy at 04:07:23Z and then `curl: (22) The requested URL returned error: 503` ending the verify script, the runs list shows five consecutive failures after run 239, and the server readback shows `.deployed_commit` = `14bff27` while `/app/msgFlowWeb/src/lib/ingest-service.ts` was replaced at 11:59 CST. Fix in commit `db58006`: the ledger checkout now passes `token: ${{ secrets.LEDGER_REPO_TOKEN }}` (repository secret created 2026-12-15 via the encrypted-value API), the deploy step writes `.deployed_commit` after the running container is confirmed to use the image that was just loaded, and the verify step asserts that marker and records the verification outcome separately in `.deployed_verified`, so a failed assertion can no longer make the marker disagree with the running release; the verify script also traps `ERR` to name the failing line. Next: confirm the run for `db58006` deploys, that `.deployed_commit` equals the deployed SHA, that `.deployed_verified` appears only when verification passes, and that a failed verification leaves the marker naming the release that is actually running.

3. `OPEN` Restore the missing human `SignalOverride` overlay for archived intraday review. Evidence: `src/lib/channel-archive.ts` `readArchivedIntradayFor()` only calls `filterArchivedIntraday()` and has no `SignalOverride`/`readOverrides` path, while `readArchivedPlanFor()` already applies overrides. Next: align archived intraday review with plan semantics and add regression coverage.

4. `VERIFY` Re-verify the 2026-12-14 and 2026-12-15 `/intraday` recovery after the archive trust gate and UTC wall-clock fixes. Evidence: commits `14bff27` and `9aa0695` exist; the latest production incident remains open because the container/pool problem blocks trustworthy archive generation and readback. Next: confirm a trusted non-empty session archive, digest snapshot, and day-specific lookback once the pool incident is resolved.

5. `OPEN` Confirm the remaining 2026-12-13 user-table cascade recovery gaps: `PointsHistory` and `PageEvent` may have missing date ranges, and the incident report/scripts do not yet prove those tables are complete. Evidence: `docs/PRODUCTION_USER_DELETION_2026-12-13.md` documents the cascade loss and says the listed recovery snapshots must be checked against `PointsHistory` and `PageEvent`. Next: compare dated snapshots/backups, record exact restored and unrecoverable ranges, and update the incident record.

6. `OPEN` Complete the pending SignalClassification performance work: vertical cold/hot split for `contextJson`, timing/SQL/cache-hit observability in `signal-ledger-read.ts` and `intraday-signals.ts`, and an execution-plan check for the `MessageImage.ocrStatus='success'` path. Evidence: `docs/PERFORMANCE_AUDIT_2026-12-13.md` lists these as deliberately deferred pending independent production measurement. Next: collect fresh `EXPLAIN (ANALYZE, BUFFERS)` and read-path timings, then implement only the proven split/index changes with backup and readback.

7. `OPEN` Remove the remaining paper-desk rebuild N+1 round trips and stale-version cleanup risk, then verify incremental rebuild behavior. Evidence: `docs/PERFORMANCE_AUDIT_2026-12-13.md` records that `PaperNav` and other rebuild stages were partially batched, while `PaperSignal` stale-version cleanup and the remaining per-row loops need a production-shaped replay. Next: add a scoped regression, run a channel-level replay, and verify zero duplicate/stale paper rows.

8. `OPEN` Complete the performance operations batch that remains after the P0 pool fix: runtime-stats write throttling/batching, `/intraday` afterCursor incremental refresh, brief/intraday query de-duplication and parallel reads, and wordcloud/paper source-watermark skips. Evidence: the performance review items remain open; no production readback has been recorded for these paths after 2026-12-15. Next: implement and measure one item at a time, recording results in this ledger.

9. `DONE` Make the TODO intake contract enforceable across the workspace: add the missing root `AGENTS.md`, update both repository entry files, require one clarifying question only when needed before execution, and gate commits/releases with a runnable validator. Evidence: root, Trading, and Web `AGENTS.md` rules added; `scripts/verify_project_todo.py` plus 7 passing unit tests; both repositories use `.githooks` and passed `pre-commit`; Trading CI, Web gate/deploy, and Web `verify-release.sh` run the ledger gate; Web CI removes the temporary ledger checkout and `.dockerignore`/rsync exclude `workspace` to prevent deployment contamination; 2026-12-15 validation reports `9 items, 9 active`. Next: retain this gate and update the ledger before every future request.

10. `BLOCKED` Rebuild the 2026-12-14 intraday session archive, which is still a 188-byte empty shell (`channels:[]`, `totalSignals:0`, `digest:null`) while the v15 ledger holds 101 buy / 58 sell rows for that window. Evidence: production readback 2026-12-15 of `ChannelSessionArchive` MD5 `032ebee0316b0765b6327254575b1c61`; verified targeted backup `/app/backups/intraday-archive-rebuild-20261215/pre_rebuild.dump` sha-256 `c4f2cd81e99e2d36514f73853015437293975c2bffb4d8d976f1c71d98e9a127` with `pg_restore --list` showing both tables; `SIGNAL_RULE_VERSION=2026-12-09.v15` is ready (96/96 channels) and `lastClosedSessionUtc` resolves to 2026-12-14, so the no-code call `/api/cron/channel-archive?kind=intraday` is the correct path. Blocked by: item 1 - 8 retries all returned HTTP 500 `Unable to start a transaction in the given time`, and `/api/health` now times out at 20s. Next: rerun the same call once item 1 clears, then verify a non-empty payload and an unchanged plan MD5 `7f39747bb2792e60193b2940ffdfbe17`.

11. `VERIFY` Make manual file edits predictable in this Windows workspace after repeated failures caused by shell selection, nested quoting, PowerShell execution policy, and a broken `apply_patch` wrapper. Evidence: commands were sent through the Bash shell on Windows; quoted `node`/`npm` invocations were split into a single executable name; PowerShell `.ps1` execution was blocked; and the wrapper points to a missing `apply_patch`.exe. Next: document and verify one short, deterministic patch workflow using `git apply` plus `git diff --check`, and reference it from the repository agent instructions.

## Status summary

- `OPEN`: 3, 5, 6, 7, 8.
- `VERIFY`: 1, 2, 4, 11.
- `DONE`: 9.
- `BLOCKED`: 10.
- Historical items retained: 0.
