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