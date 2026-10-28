# Project Work Queue

Last reviewed: 2026-10-28 (Asia/Shanghai)

Status terms: `DONE` means verified at the stated scope; `CODE PUSHED` is not production verification; `BLOCKED` means an external credential, provider token, or production observation is required.

Authorization status for 2026-10-28: the user has authorized the previously deferred work. SSH authentication still has not succeeded, so no remote command, database write/cleanup, service restart, deployment, or production verification has occurred. Web code changes are pushed; production release verification remains pending.

## Priority 0: Production data and release verification

1. `BLOCKED` Verify Web commits `22ce917` and `b1c914f`, plus Trading commit `4f0fb8f`, deployed, including runtime/container identity and active Trading process path. All commits are pushed; CI and server state have not been independently verified in this session.
2. `BLOCKED` Refresh the live OCR pending count and age distribution. The previous read-only snapshot reported 8,919 pending images, 1,619 older than seven days, and 16 pending images in channel `81e8687a-b2f2-4dca-a724-67abaf5e9243`; these are not current counts.
3. After deployment and backup, mark only images older than seven days terminal (`failed`) by the exact `(feishuMsgId, imageKey)` pair, then remove matching local OCR outbox entries only after Web confirms the update. Do not delete messages or image rows. Entries without a valid source timestamp must remain queued.
4. Repair the existing `2026-10-27 07:42` message in channel `81e8687a-b2f2-4dca-a724-67abaf5e9243`: if its stored body is exactly `图片`, clear the body and retain its image rows. Verify the resulting database row and image statuses.
5. Re-audit all channels for placeholder/dirty message bodies and ingest gaps, including `cmvjis7xd0u0r51ma6m22wr1u`. Obtain fresh database evidence before changing historical rows or re-ingesting.

## Priority 1: Feature behavior and release checks

6. `CODE PUSHED; RELEASE VERIFY PENDING` `/kol-compare`: channel analysis is requested asynchronously with a concurrency cap of 3, stable keyset pagination and a 600,000-character default budget (900,000 hard cap), exact message evidence, and one final cross-channel comparison. The redundant de-AI rewrite is removed. The page now shows completed, active, and queued channels plus a progress bar. Its selectable scope is now all active/listed non-research channels with at least one message in the current KOL time window, regardless of the current user's subscription; the API validates the same rule for single-channel and comparison requests. Web commit `b1c914f` is pushed. Prompt/parser/scope tests pass. Actual provider context limits and production behavior remain unverified. The user will supply a suitable MiniMax token separately; code work must not depend on it.
7. Verify the pushed settings changes in production: anonymous `GET /api/admin/settings` returns 401; the worker uses the authenticated lightweight interval endpoint and applies changes within the 24-hour refresh window, including `200` and `304` cases.
8. `INPUT POLICY CONFIRMED; OUTPUT UPDATE LOCAL` `/digest` input remains unchanged: one query per channel, maximum 500 messages and default 120,000 characters. The local output now follows the KOL-style channel view (core view, attitude, source-checked quotes); the character/count settings were not expanded. Verify after push/deploy. Provider input-token limits remain unverified.
9. `CODE PUSHED; RELEASE VERIFY PENDING` Commit `8b514f9` preserves all valid URLs despite legacy domain/short-link filters, including `pan.baidu.com`; it clears only a standalone `图片` placeholder at the worker ingest source while retaining image/OCR payloads. The full local suite passes (168 tests); confirm against real post-deployment messages along with card `br` line breaks, `sent_time` as `createdAt`, and discarded `header.title` metadata.
10. Recheck Web-to-Trading channel config after the verified one-time sync to 93 tasks. Do not add a periodic sync job or restart services unless evidence shows it is needed; preserve the current hot-reload design.

## Priority 1: Confirmed security and data-integrity fixes

11. Fix the archive/delete race in `message-history.ts`; only delete live rows whose archive insert is confirmed successful, with regression tests.
12. Remove the crawler bearer token from source and logs; read it from environment and rotate the production credential through an approved process.
13. Separate registration verification codes from `SystemSettings`, add expiry/cleanup, and remove stale abandoned codes. The settings GET authorization fix is already code-pushed but still needs production verification.
14. Add bounded per-user AI rate/credit controls, starting with expensive AI routes and `/kol-compare`; keep any rewrite pass bounded and observable.
15. Add in-flight request coalescing to `cachedJson` and regression tests for concurrent cache misses.
16. Add database-side limits/cursors to confirmed unbounded admin, OCR-failure, and research queries.
17. Make missing/malformed LLM endpoint configuration fail closed; never send API keys to the hard-coded plaintext HTTP fallback.
18. `CODE COMPLETE; RELEASE/OPS PENDING` Trading webhook code now rejects missing signatures/tokens, protects manual deploy with a separate token, and reads all secrets only from environment variables; Flask is declared and 3 helper tests pass. Still configure `WEBHOOK_SECRET`, `MANUAL_DEPLOY_TOKEN`, and `SYNC_TOKEN` in the production secret store, deploy, verify legitimate/unauthenticated requests, and review/close public port 5000 through an approved ops change.
19. `CODE COMPLETE; RELEASE/OPS PENDING` Trading polling now defers the chat cursor when a required webhook delivery fails and stops the current page, preventing later messages from advancing past the failed message. Local `py_compile` passed and the focused non-filesystem tests passed; production retry behavior and deployment remain pending.
20. `CODE COMPLETE; RELEASE/OPS PENDING` Deployment backup now excludes ephemeral `tmp_state` lease/stale/temp files and restores only persistent state, preventing the observed `cp: cannot stat ...lease.json` race from aborting a staged deployment. Validate the script on the next authorized release.
21. `CODE COMPLETE; RELEASE/OPS PENDING` Lease acquisition now serializes stale-owner inspection/replacement and heartbeat/release operations with a POSIX guard file, preventing an expired lease from being moved after another process has already replaced it. Local lease and ingest regressions pass; validate on Linux after deployment.
22. `CODE COMPLETE; RELEASE/OPS PENDING` Batch summaries now expose webhook attempts and skips separately while retaining the existing success/failure fields; delivery counts are per card paragraph, not per fetched message. The watchdog's current-invocation log isolation is present in source. Confirm both behaviors from deployed worker logs.
23. `CODE COMPLETE; RELEASE/OPS PENDING` `TEXT_SELF_SUFFICIENT_PATTERNS` now uses real UTF-8 terms (`网盘`, `提取码`, `密码`, `二维码`) instead of mojibake literals, with positive and negative regression tests. Verify OCR retry behavior on real post-deployment messages.
24. `CODE COMPLETE; DEPLOYMENT PENDING` Removed the persistent URL set from the worker hot path after confirming it never changed webhook delivery or per-message ingest links; it only caused each worker cycle to load/occasionally rewrite up to 50,000 URLs. README now documents actual behavior: duplicate links in separate messages are retained with their source context. No production state files were touched.
25. `CODE PRESENT; PROD VERIFY PENDING` OCR entries older than seven days are terminalized in both retry and failed outboxes; removal is deferred unless Web status sync succeeds. The zombie cleanup also covers both outbox types, now with regression coverage. Recheck live queue counts and DB statuses before any cleanup.

## Priority 2: Production architecture findings requiring fresh evidence

26. Verify `/app/msgflowtrading` is the sole active Trading runtime/config tree; inspect legacy `/root` and `/opt` copies and old cron ownership before disabling anything. Do not introduce a periodic channel sync.
27. Verify the Trading deployment marker, source/runtime parity, service process paths, and real ingest/OCR results after deployment.
28. Measure before promoting broader findings: timestamp type migration, `User.name` uniqueness, Redis cache-key redesign, replacing `lark-cli`, Docker image/dependency reduction, log/journald/temp cleanup, and file-queue migration.

## Completed checkpoints

- `DONE` One-time Web-to-Trading channel sync applied 93 tasks on 2026-10-27; worker logs subsequently observed tasks 91-93. Recheck after the next verified deployment.
- `CODE PUSHED` Trading commits `4f0fb8f` and `8b514f9`: include exact `图片` placeholder handling at the ingest source, seven-day OCR expiry, terminal Web status sync, delivery/lease/webhook hardening, deployment backup protection, and unrestricted URL preservation.
- `CODE PUSHED` Web commit `22ce917`: includes exact placeholder cleanup and pair-scoped terminal OCR updates, settings authorization/light endpoint, KOL asynchronous analysis, progress display, and KOL-style Digest output while preserving the 500-message/120,000-character Digest input policy.
- `CODE PUSHED` Web commit `b1c914f`: expands `/kol-compare` to all active/listed non-research channels with messages in the current time window, and applies the same eligibility rule to channel analysis and comparison requests.
- `DONE` Trading focused unit tests: 49 passed. Web business suite: 101 passed, 4 failed for pre-existing fixture mismatch and missing `DATABASE_URL` in database-backed tests; rerun with the correct test environment before release sign-off.
- `DONE` Local Trading regression on 2026-10-28: all 168 discovered tests passed, including the image-only ingest payload assertion, standalone image-placeholder normalization, unrestricted URL preservation, batch summaries, UTF-8 content patterns, OCR outbox cleanup, lease, ingest, OCR, parser, worker cursor, settings polling, and webhook coverage.
- `DONE` Source audit confirmed `run_worker` reads only the current invocation's appended log bytes, preventing older same-day `__PUSH_OK__` markers from resetting the watchdog. Production runtime still needs verification.
- `DONE` Deployment failure analysis documented in `DEPLOYMENT_TROUBLESHOOTING.md`: the failing `cp` targeted ephemeral lease state; the deploy script now excludes lease/stale/temp files from backup and restore. Shell execution remains pending on a Linux host.
- `DONE LOCALLY` `/digest` now returns a structured channel core view, attitude, and exact source-validated quotes while retaining the existing single-query/500-message/120,000-character input policy. Three focused parser/prompt tests pass; TypeScript passes. Full business tests have 111 passes and 3 DB-backed failures because local `DATABASE_URL` is unset.
- `DONE LOCALLY` `/kol-compare` shows completed, active, and queued channel counts, currently active channel names, and completed-channel progress while per-channel requests load context and analyze. Scoped lint passes for the KOL page. No server-streamed per-page/token progress is exposed; the UI reports request-level progress only.

## Access and safety notes

- No production write or database repair has been performed for the current OCR cleanup task.
- Remote verification/repair requires the approved SSH/deployment access path. Do not search shell history, private agent state, or unrelated files for credentials.
- Every historical database cleanup requires a fresh read-only count, backup, exact message/image identifiers, narrowly scoped update, and read-back verification.
