# Repository Operating Rules

## Mandatory TODO intake

The single work ledger is `E:\msgflow\msgflowtrading\PROJECT_TODO.md`.
Before investigation, code changes, tests, deployment, or cleanup, read it and
register or update a numbered item with objective, status, evidence, and
`Next:` or `Blocked by:`. Set the item to `IN_PROGRESS` before acting. Before
finishing, run `python scripts/verify_project_todo.py PROJECT_TODO.md --max-age-days 7`.
Never report `DONE` without reproducible evidence.

Every progress or final reply must report the current item, completed items,
all remaining non-DONE items, and the next action from the ledger.

If the request is ambiguous, ask at most one concise question about the single
fact that materially changes the implementation. If the code, data, and context
are sufficient, record the reasonable interpretation and proceed without
waiting for repeated confirmation.

## Deployment memory

Before changing deployment or server runtime behavior, read `DEPLOYMENT_TROUBLESHOOTING.md`. The production runtime is under `/app`; the active Trading tree is `/app/msgflowtrading` and the active Web tree is `/app/msgFlowWeb`.

Do not assume a successful Git push means the server updated. Verify the same path in Git, systemd, and the running process command line. A deployment must stop services and their child processes, back up runtime state, update the checkout, restore state, restart the complete process tree, and verify pipeline output.

## Shell and patch rules

Use the shell syntax that matches the command. Bash heredocs and `<` redirection are not PowerShell syntax. On Windows, pass UTF-8 patches to the repository patch tool without relying on the PowerShell pipeline's default encoding. After any command failure, inspect state and the exact error before retrying. Before using `apply_patch`, read `DEVELOPMENT_LESSONS_WINDOWS_AGENT_EDITING.md`; the local wrapper is known to be broken, so use the documented UTF-8 edit flow instead.

## Data repair rules

For abnormal database content, back up first, count and sample records second, and use an explicit predicate third. Never delete or re-ingest records based only on a broad text search. Distinguish text ingest, image download, OCR, cleanup, and OCR-result ingest in the verification report.
