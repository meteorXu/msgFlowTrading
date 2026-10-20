# Repository Operating Rules

## Deployment memory

Before changing deployment or server runtime behavior, read `DEPLOYMENT_TROUBLESHOOTING.md`. The production runtime is under `/app`; the active Trading tree is `/app/msgflowtrading` and the active Web tree is `/app/msgFlowWeb`.

Do not assume a successful Git push means the server updated. Verify the same path in Git, systemd, and the running process command line. A deployment must stop services and their child processes, back up runtime state, update the checkout, restore state, restart the complete process tree, and verify pipeline output.

## Shell and patch rules

Use the shell syntax that matches the command. Bash heredocs and `<` redirection are not PowerShell syntax. On Windows, pass UTF-8 patches to the repository patch tool without relying on the PowerShell pipeline's default encoding. After any command failure, inspect state and the exact error before retrying.

## Data repair rules

For abnormal database content, back up first, count and sample records second, and use an explicit predicate third. Never delete or re-ingest records based only on a broad text search. Distinguish text ingest, image download, OCR, cleanup, and OCR-result ingest in the verification report.