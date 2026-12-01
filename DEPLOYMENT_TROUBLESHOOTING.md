# Deployment Troubleshooting Record

This document records the deployment failures found during the October 2026 Linux migration. Read it before changing server paths, systemd units, webhook handlers, or CI/CD scripts.

## Failures observed

1. Two runtime trees existed: `/root/msgflowtrading` and `/opt/msgflow/msgflowtrading`. systemd ran one tree while Git and webhook deployment used the other.
2. `/root/msgflowtrading` was not a Git checkout. A successful push could not update the code that systemd actually executed.
3. The old webhook used hard-coded `/opt/msgflow/msgflowtrading`, copied code to `/root/msgflowtrading`, and restarted a nonexistent `msgflowtrading.service`.
4. The server Web checkout had no usable commit history and used a GitHub SSH remote without server credentials. `git fetch` failed with `Repository not found`.
5. A Git checkout copied from a non-root owner triggered Git `dubious ownership`. Always normalize ownership and configure `safe.directory` before Git operations.
6. PowerShell does not support Bash heredocs or Bash input redirection. Do not repeatedly retry Bash syntax in PowerShell. Use a real Bash shell, a UTF-8 patch file, or a PowerShell-native edit method.
7. `apply_patch` on Windows requires a UTF-8 patch argument. PowerShell's default pipeline encoding can corrupt the patch. Write UTF-8 without BOM and invoke the patch wrapper through `cmd.exe` when needed.
8. Stopping only the parent worker is insufficient. `msgflowtrading.py`, `msgflow_worker.py`, `ocr_queue_consumer.py`, and `lark-cli` children can remain alive and process old code.
9. A healthy process is not proof of a healthy pipeline. The required evidence is a settings HTTP 200, a batch summary with fetched/pushed/ingested counts, and separate OCR success/ingest evidence for image messages.

## Canonical production layout

```text
/app/msgflowtrading
/app/msgFlowWeb
/app/msgflowweb.env
/app/shared_tmp
/app/backups
```

Only `/app/msgflowtrading` is the Trading Git checkout and runtime tree. Do not reintroduce `/root/msgflowtrading` or `/opt/msgflow/msgflowtrading` as active runtime directories.

## Required deployment order

1. Check the actual systemd `WorkingDirectory` and `ExecStart`.
2. Check the target is a Git checkout, its remote, branch, ownership, and current commit.
3. Back up `.env`, `sync_config.json`, persistent `tmp_state` state, and logs. Exclude runtime lease files (`*.lease.json`, `*.lease.lock`, `*.stale.*`) and interrupted atomic-write leftovers (`*.tmp`); they are not portable deployment state and can disappear while services stop.
4. Stop both systemd services.
5. Terminate leftover Trading, worker, OCR consumer, and lark-cli children owned by the target tree.
6. Fetch and hard-reset the target checkout to `origin/master`.
7. Restore server-owned runtime state and permissions.
8. Reload systemd and start webhook plus dynamic worker.
9. Verify all child processes belong to the target tree and no old tree is running.
10. Verify settings, lark-cli fetch, text ingest, image download, OCR, cleaned OCR ingest, and database counts.

For a staged-source deployment (`SOURCE_DIR` is set), also make a mode-700 snapshot
of the active source tree before stopping services. Exclude only separately backed-up
runtime state (`.env`, `sync_config.json`, `tmp_state/`, `logs/`), Git metadata, and
the deployment marker. If the deployment fails, restore this exact snapshot; do not
use the server checkout's `HEAD` as a substitute because the live `/app` source may
have been staged from a different commit. If source restoration fails, leave both
services stopped and report the rollback failure instead of starting mixed files.
Back up and restore `.deployed_commit` separately so a failed deployment cannot
leave a marker that describes the rejected source.

Never run `git reset --hard` before backing up server-owned runtime state. Never report deployment success from `systemctl is-active` alone.

If a deployment backup reports `cp: cannot stat ...tmp_state/...lease.json`, treat it as a runtime-file race. Lease files, their lock companions, and interrupted atomic-write leftovers are ephemeral coordination state; stop services, remove them after confirming the worker children stopped, back up only persistent `tmp_state` files, and do not restore those ephemeral files.

## Pipeline diagnosis

- `Settings response: HTTP 200` and `Got interval: 30s` prove the scheduler settings path.
- `fetched > 0` proves lark-cli returned messages to the worker.
- `pushed > 0` proves downstream webhook/push processing succeeded.
- `ingested > 0` proves text/message ingest reached the database.
- Image problems must be traced through download, OCR provider response, cleanup, and image/message ingest logs separately.
- A batch with `fetched=3 pushed=3 ingested=3` proves the text path, but says nothing by itself about OCR.

## Remote command discipline

- Run read-only inspection first and capture the exact failing command and exit code.
- After a failure, inspect state before retrying; do not rerun the full migration blindly.
- Use one shell syntax per command. PowerShell commands stay PowerShell; Bash commands run through Bash.
- Do not put secrets in repository files, commits, or diagnostic output.
- Back up before database cleanup or bulk re-ingest. Start with a count and a sample query, then execute only an explicit predicate.

## GitHub push proxy policy

GitHub operations use a direct connection by default. Do not persist a proxy in the
repository's `.git/config`, PowerShell profile, `.env`, Docker Compose, systemd units,
or application code. This keeps GitHub access isolated from production runtime
traffic and prevents a local-only proxy from breaking the server, OCR, LLM, or other
outbound requests.

The proxy below is an exception mechanism for an individual `git push` only. Use it
after a direct push has actually failed with a GitHub connection error, and only for
the command that needs it. It must not be used for `git clone`, `git fetch`,
`git pull`, or any other GitHub operation. Replace the port if the local proxy listens
elsewhere.

PowerShell, one command only:

```powershell
$env:HTTP_PROXY='http://127.0.0.1:7890'; $env:HTTPS_PROXY='http://127.0.0.1:7890'; git push origin master; $code=$LASTEXITCODE; Remove-Item Env:HTTP_PROXY,Env:HTTPS_PROXY -ErrorAction SilentlyContinue; exit $code
```

Bash, one command only:

```bash
HTTP_PROXY=http://127.0.0.1:7890 HTTPS_PROXY=http://127.0.0.1:7890 git push origin master
```

Do not use `git config --global http.proxy`, `git config --global https.proxy`, or a
persistent `http_proxy` environment variable. Do not put these variables in a
PowerShell profile, `.git/config`, `.env`, Dockerfile, Docker Compose, systemd unit,
CI/CD script, or shell wrapper. After the push, close the command process or explicitly
remove the variables, then confirm that all four proxy variables are absent. Verify
the live remote SHA rather than trusting only the cached `origin/master` ref. If the
direct path works, do not enable the proxy at all.

The proxy is for code-push transport only. Never use it for browser automation,
`curl`, package installation, Docker pulls, server SSH/SFTP, OCR, LLM requests, or any
application runtime traffic. A deployment workflow must not inherit a developer's
local proxy address; production uses its own separately managed network configuration.

## Deployment proof and stale-runtime diagnosis

A successful local commit, `git push`, or green-looking service status is not sufficient proof that production runs that code. Record and compare these identifiers in order:

1. Local commit SHA and the exact changed files.
2. GitHub `master` SHA from a live remote query, not only the cached `origin/master` ref.
3. The GitHub Actions run's `head_sha` and result. The workflow checks out and stages that exact SHA.
4. `/app/msgflowtrading/.deployed_commit`, which must equal the Actions SHA.
5. Hashes of the changed staged files and their `/app/msgflowtrading` copies.
6. `systemctl show` `ExecStart`, `WorkingDirectory`, and `MainPID`; then verify `/proc/<MainPID>/cwd` and inspect the complete child process tree, including Python workers, OCR consumers, and `lark-cli`.
7. Runtime logs and database content for the behavior being changed. Process health does not prove message quality or OCR success.

On 2026-11-04, production read-only inspection found both services active under
`/app/msgflowtrading`; the active source matched staging for marker
`968d11b0eb738c2faa4a17b6f1befb66b91d8599`. The server Git `HEAD` was
`e0fad39299f67240be9dc34e748c3ae3d74af307`, and 43 paths differed from that
checkout. This is not by itself evidence that the running source is wrong: use the
deployment marker, staged-file hashes, and process path to identify the active
release. It does mean rollback must preserve the active source snapshot rather than
resetting to the server Git `HEAD`.

If these identifiers disagree, stop calling the release deployed. Identify the first point of divergence before retrying. A network failure while querying GitHub means the remote SHA and Actions state are unverified; do not infer success from a local tracking ref.

### Runtime configuration is separate from source deployment

The current Trading workflow ignores changes limited to `sync_config.json`. The deploy script also excludes that file from rsync and backs up/restores the server copy. Therefore a code deployment can succeed while production still has old channel or keyword configuration. Verify the authoritative config-sync path and inspect the resulting file under `/app/msgflowtrading`; do not expect a Trading source deploy to overwrite it.

On 2026-10-25, read-only inspection found both Trading systemd services active under `/app/msgflowtrading`, but the server marker was `841abbcb2afc48e4a37f1a230eb3bac1e5b6de9c`. The local candidate was `1e88d11`, while the cached `origin/master` was `5fe3f6e`; a live GitHub query failed, so the remote and Actions state were not verified. The server also had a root crontab entry running `/root/msgflowtrading/sync_channels_from_web.py` every 17 minutes. Treat this as a legacy competing config writer: inspect its effects and ownership before disabling it, and verify that it cannot overwrite the canonical `/app` configuration.

## Database content repair

Filtering future messages does not repair rows already stored in Web's database. Before removing or re-ingesting records containing a configured keyword:

1. Confirm the database used by the public Web application and identify the exact table/column and channel relation.
2. Run a read-only count and inspect representative rows, including message IDs and message timestamps.
3. Back up the affected data or database and record the backup location.
4. Apply a narrowly scoped predicate, then verify the remaining count is zero and report the number of affected rows.
5. Re-ingest only after confirming the Trading runtime version, channel config, cursor/watermark behavior, OCR result, and idempotent message-ID handling.

Never claim cleanup based only on a command exit code, an unrelated database connection, or a text search against the wrong schema. Keep deletion, OCR reprocessing, and successful corrected ingest as separate checkpoints.

## Shell quoting discipline

Keep PowerShell, Python, and remote Bash syntax in distinct layers. Do not place Bash command substitutions or `||` directly inside a PowerShell double-quoted command. For Paramiko, construct the Python command as a separate string and pass it as one argument; first test with a harmless read-only command. After a quoting/parser error, confirm whether the command ran at all, inspect state, and only then retry with a simpler quoting strategy. Never interpret a local PowerShell parse error as a server-side result.

## Web deployment incidents and durable fixes (2026-11-03)

These incidents affected the Web release pipeline. They are recorded here because
the Trading and Web deployments share the same `/app` production host and release
verification rules.

### Prisma P3018: dropping an index owned by a unique constraint

The migration `20261021000000_message_image_per_message` originally used:

```sql
DROP INDEX IF EXISTS "MessageImage_imageKey_key";
```

PostgreSQL rejected this with `2BP01` because the index backed a table-level unique
constraint. The durable fix is to drop the constraint, then create replacement
indexes:

```sql
ALTER TABLE "MessageImage" DROP CONSTRAINT IF EXISTS "MessageImage_imageKey_key";
```

Inspect `_prisma_migrations` after recovery and confirm `finished_at` is set and
`rolled_back_at` is null.

### Prisma P1000: Compose used the wrong database credentials

The temporary app container used for `prisma migrate deploy` did not consistently
load the server-owned production env file. It then used a password different from
the running Postgres container and failed with `P1000: Authentication failed`.

The authoritative production env file is `/app/msgflowweb.env`. Every Compose build,
migration, status check, and app replacement must use it explicitly:

```bash
docker compose --env-file /app/msgflowweb.env \
  -f /app/msgFlowWeb/deploy/debian/docker-compose.yml run --rm --no-deps app \
  ./node_modules/.bin/prisma migrate deploy
```

Verify password agreement without printing secrets, then check `/api/health` reports
`db: up`.

### Beijing date test mismatch

`buildPushedStockTemperatureSnapshot` derives `snapshotDate` in Asia/Shanghai.
The instant `2026-06-19T18:00:00Z` is `2026-06-20` in Beijing, so a test expecting
`2026-06-19` was incorrect. Keep date logic independent of the CI host timezone.

### Next.js duplicate route after a Route Group rename

The Web change moved `src/app/(main)/news/page.tsx` to
`src/app/(public)/news/page.tsx`. Both route groups resolve to `/news`; if both files
remain in the build context, Turbopack fails with:

```text
You cannot have two parallel pages that resolve to the same path.
```

Inspect the staged tree and assert there is exactly one page for `/news`.

### rsync does not remove deleted source files in the Web checkout

The Web workflow preserved server-owned env and Compose files, but its ordinary
`rsync -a` source copy did not delete files removed from Git. A file rename could
leave stale source under `/app/msgFlowWeb`, creating the duplicate route above even
when the Git commit was correct.

Use deletion-aware sync for Git-managed source directories while explicitly
excluding `/app/msgflowweb.env`, the server Compose file, runtime state, and other
server-owned data. Verify the target route tree and run `npm run build` before
changing the live container.

### `/app/msgFlowWeb` is not a Git checkout

Do not use `git -C /app/msgFlowWeb rev-parse HEAD` as Web release proof.
On 2026-12-01 the canonical production directory reported
`No commits yet on master` and every source file as untracked, while a staged
Actions deployment had deployed successfully. The Web workflow updates this tree
from `.deploy-staging/web-<sha>` and records the release in `.deployed_commit`;
the directory's `.git` metadata is not the source of truth.

For Web, require all of these together:

1. The GitHub Actions run's `head_sha` equals the intended commit and the run succeeded.
2. `/app/msgFlowWeb/.deployed_commit` equals that same full SHA.
3. The image/container start time is after the deployment began, and the container is healthy.
4. `/api/health` reports `status: ok` and `db: up`.
5. A real page or API response reflects the release-specific behavior.
### Release proof

A green image build or Git push is not deployment proof. For Web, record the exact
GitHub SHA, `/app/msgFlowWeb/.deployed_commit`, container health/start time, migration
ledger status, `/api/health`, and public HTTP status. For Trading, also verify the
systemd MainPID working directory, complete child process tree, `/app/msgflowtrading`
source marker, active `sync_config.json`, and a real fetched/ingested batch.

## Card formatting and message timestamps

- Validate interactive cards with the raw messages API and `card_msg_content_type=raw_card_content`. The `lark-cli im +chat-messages-list` shortcut can return rendered `<card>` text, which does not preserve the raw `json_card` tree needed to verify `br` nodes and the first `sent_time` element.
- The production parser must turn card `br` nodes into newline characters, exclude a valid first-element `YYYY-MM-DD HH:MM:SS` card timestamp from body text, and use that timestamp for `Message.createdAt` after converting Asia/Shanghai time to UTC.
- An idempotent `feishuMsgId` ingest is not a repair operation. The Web ingest endpoint skips an existing message's content and createdAt; it can update image OCR rows, but it will not rewrite old flattened card text. For historical formatting repair, first read the exact raw message by ID, preview parser output, back up the exact DB rows, then use a transaction constrained by channel ID, message ID, and the expected old content. Read back every row after commit.
- Do not infer parser failure from old database rows after deployment. Compare raw API output, deployed parser SHA, and the stored row. A row created before the parser fix remains unchanged until an explicit repair path updates it.

## OCR terminal download failures

- `lark-cli im +messages-resources-download --message-id ... --file-key ... --type image --output ...` is the supported command shape. Check its help and probe one known image before changing flags.
- Classify Feishu `14005 Resource Has Been Deleted` as terminal `resource_deleted`; classify authorization failures as terminal `resource_permission_failed`; keep network/timeouts retryable. Do not put permanent resource errors back into the normal retry loop.
- Keep the message ID and image key in terminal logs/state. Sync a failed image status to Web when the message already exists, but never replace Feishu's placeholder body with placeholder text. A real body, including an empty body with a structured image payload, must remain representable.
- Separate download evidence from OCR evidence: a successful resource download does not prove OCR provider success or DB update. Verify the OCR event, cleaned text, ingest response, and resulting `MessageImage` plus `Message.content` rows.

## Channel configuration versus global filters

- `/api/admin/channels/sync` provides channel task definitions. Trading refreshes those tasks from Web; this endpoint does not carry `global_filters`.
- `sync_config.json` is server-owned during source deployment and is excluded from normal rsync, so source deployment alone cannot add a keyword to production filters. Check the active server file after config-only pushes and verify the actual filter list, not only channel count or task refresh logs.
- Channel changes and global filter changes therefore have different evidence paths: verify Web notification/webhook and task refresh for channels; verify the runtime `global_filters.keywords` for content filtering.

### Per-channel keyword rules during Web task synchronization

The Web Admin channel-sync payload does not currently include task-level
`keywords`. Trading must preserve an existing runtime rule when the incoming Web
task omits that field, but must honor an explicit `keywords: []` as a request to
clear the rule. The Git publisher must apply the same merge rule when rebuilding
`sync_config.json` from the GitHub version: pass the current active runtime config
as `runtime_fallback`, or a config-only sync can silently erase a Trading-only
keyword rule. Focused local tests cover both omission and explicit empty-list
behavior.

Before activating a production rule, compare the Web Admin task projection with
the live runtime config, back up the complete database to a new timestamped file,
verify the dump with `pg_restore --list`, and record the exact database predicate
and counts. Do not reuse a previously existing dump as proof of a fresh backup.
Inspect foreign keys before deleting matching messages; `MessageImage`,
`MessageLink`, and `MessageArtifact` cascade, while `StockFactEvidence` retains a
row with a null message reference. Keep old OCR queue processing out of scope.

## Verified Web audit backlog (2026-10-27)

The following items were checked against the current Web source and/or the recorded production snapshot. A report finding is not treated as fixed merely because a local edit exists; production deployment and behavior still need separate evidence.

### Confirmed and queued for correction

1. **Registration-code exposure and storage separation** — `registration.ts` stores the pending code, email, and expiry in `SystemSettings` under `register_code:*`. The existing `admin/settings` endpoint used to expose the full key/value table; the local worktree now has the admin check, but production still needs deployment verification. The durable fix is a separate verification-code store with expiry/cleanup, plus removal of stale abandoned codes.
2. **Crawler bearer secret in source and verbose auth failure logging** — `src/app/api/stock/temperature/push/route.ts` contains a literal token and logs both received and expected values on failure. Move the secret to an environment variable, use constant-time comparison, and rotate the exposed token.
3. **Archive/delete race can lose a re-ingested message** — `message-history.ts` uses `createMany({ skipDuplicates: true })` and then deletes every selected `Message` row regardless of how many history rows were created. Delete only rows whose archive insert succeeded, or make the archive operation idempotent per `feishuMsgId` before deletion.
4. **AI request cost controls are missing** — the source has no shared per-user rate/credit gate on the AI routes, and `/kol-compare` additionally performs post-generation rewrites. Add a common request budget and make any optional rewrite explicit and bounded.
5. **Cache stampede** — `cachedJson` has no in-flight promise map. Concurrent misses can invoke the same LLM loader multiple times. Add per-process in-flight coalescing and keep Redis as the cross-process cache.
6. **Unbounded admin/research reads** — the OCR failure list loads all matching events before grouping, and several admin/research queries need explicit limits or cursor pagination. Add database-side limits and pagination before further production growth.
7. **Default LLM endpoint is plaintext HTTP** — `llm-config.ts` has a hard-coded HTTP fallback. Production environment values may override it, but a missing/malformed environment must fail closed rather than send an API key over HTTP.
8. **Trading runtime has multiple operational risk points** — the file lease, config ownership, OCR orphan reconciliation, and deployment marker must remain in the queue until production evidence proves one active `/app` tree, one authoritative config, and converging OCR retry/orphan states. The earlier snapshot confirmed 93 active Web channels versus 77 `/app` tasks.

### Confirmed locally but deployment/production verification is still pending

1. The lightweight fetch-interval endpoint and authenticated full settings GET exist in the Web worktree. Deploy and verify the running Web container, then verify Trading receives `200/304` and applies the interval within the intended 24-hour refresh window.
2. The Trading webhook still contains optional-signature acceptance for GitLab/GitHub and an unauthenticated `/deploy/manual` route in the local source. Make missing signatures fail closed, remove or protect manual deployment, move the secret to environment configuration, and replace the Flask development server before exposing it.
3. The Trading ingest client now keeps the queue when URL/token configuration is missing, but this change is not production-proven until a deployment marker, process path, and real ingest response are captured.

### Not promoted to a change task yet

- Changing `User.name` to unique, deleting duplicate/dead UI files, changing timestamp columns, replacing `lark-cli`, Redis key redesign, and broad dependency/image cleanup require a migration or production workload measurement first.
- Claims about exact CPU, traffic, process counts, and provider failure percentages remain observational until reproduced from current logs/metrics.
- The healthy channel-message read path and SSE permission flow were reviewed as sound; no change is queued there.

## Current work queue checkpoint (2026-10-27 23:40 Asia/Shanghai)

### Completed this checkpoint

1. **One-time Web → Trading channel sync executed through Paramiko.** The server backed up `/app/msgflowtrading/sync_config.json` to `/app/backups/channel-sync-manual-20261027_233940`, applied **93** Web Admin tasks (previously 77), and pushed the updated configuration. GitHub `master` changed from `281b0a3585b3706aadfcb12c062447aa38852eb3` to `d30ff551b670d6df3349ec6f24e9f4b291c57f01`. This was a config-only update; no full Trading restart was requested.
2. **Per-channel digest input budget raised in the Web worktree.** `/digest` now defaults to 500 messages and 120,000 characters per channel, preserves message timestamps/IDs, and truncates at message boundaries. The limits can be overridden with `DIGEST_MAX_CHANNEL_MESSAGES` and `DIGEST_MAX_CHANNEL_CHARS`. TypeScript checking found only pre-existing `investmentStyle` test fixture errors; the new code had no reported type error. A direct smoke test for the new KOL evidence helper passed.

### In progress

1. **Deploy and verify the Web worktree changes.** Existing unrelated Web modifications remain uncommitted; no production deployment is claimed yet.
2. **Runtime confirmation of the 93-task config.** The active file, GitHub push, and subsequent dynamic-worker batches are now proven; logs showed Tasks 91, 92, and 93 after the sync.

### Pending next tasks

1. Convert `/kol-compare` from one large synchronous cross-channel LLM call into bounded per-channel asynchronous extraction plus a compact evidence-based comparison step. The current helper/parser exists locally but is not yet wired into the production result/UI.
2. Deploy the already-local settings/interval endpoint fix and verify anonymous access is denied and Trading receives `200/304` without full settings payloads.
3. Fix the confirmed Web security/data items above, in order: registration-code storage/exposure, crawler token rotation, archive/delete race, AI rate/credit limits, cache stampede, unbounded admin reads, and plaintext LLM fallback.
4. Reconcile OCR orphan/pending records and invalid historical messages only after the running Trading SHA, active config, and exact Web database are verified.

**Follow-up evidence:** the post-sync worker check observed `Task 91`, `Task 92`, and `Task 93` in successive 15-second batches, so the hot-loaded 93-task configuration is now confirmed. Those same summaries reported `pushed=0` alongside `ingested=5227`; treat that metric combination as a separate observability/semantics issue, not as proof that all downstream message content is correct.

### Acceptance evidence for the queued security/data items

- No anonymous access to settings or registration-code values; no secret/token values in source or logs.
- Archive repair test proves a duplicate history insert does not delete the live message.
- Concurrent cache test proves one loader call per cache key in a process.
- Admin/OCR/research endpoints show bounded SQL result counts and stable pagination.
- Production proof includes Web image/container ID, deployed commit, service process path, and one real request/DB result; local tests alone are insufficient.
