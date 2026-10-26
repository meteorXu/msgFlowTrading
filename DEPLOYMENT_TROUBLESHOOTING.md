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
3. Back up `.env`, `sync_config.json`, `tmp_state`, and logs.
4. Stop both systemd services.
5. Terminate leftover Trading, worker, OCR consumer, and lark-cli children owned by the target tree.
6. Fetch and hard-reset the target checkout to `origin/master`.
7. Restore server-owned runtime state and permissions.
8. Reload systemd and start webhook plus dynamic worker.
9. Verify all child processes belong to the target tree and no old tree is running.
10. Verify settings, lark-cli fetch, text ingest, image download, OCR, cleaned OCR ingest, and database counts.

Never run `git reset --hard` before backing up server-owned runtime state. Never report deployment success from `systemctl is-active` alone.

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

## Deployment proof and stale-runtime diagnosis

A successful local commit, `git push`, or green-looking service status is not sufficient proof that production runs that code. Record and compare these identifiers in order:

1. Local commit SHA and the exact changed files.
2. GitHub `master` SHA from a live remote query, not only the cached `origin/master` ref.
3. The GitHub Actions run's `head_sha` and result. The workflow checks out and stages that exact SHA.
4. `/app/msgflowtrading/.deployed_commit`, which must equal the Actions SHA.
5. Hashes of the changed staged files and their `/app/msgflowtrading` copies.
6. `systemctl show` `ExecStart`, `WorkingDirectory`, and `MainPID`; then verify `/proc/<MainPID>/cwd` and inspect the complete child process tree, including Python workers, OCR consumers, and `lark-cli`.
7. Runtime logs and database content for the behavior being changed. Process health does not prove message quality or OCR success.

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
