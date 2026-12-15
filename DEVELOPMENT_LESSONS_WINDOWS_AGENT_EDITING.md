# Windows Agent Editing Lessons (2026-12-15)

## Purpose

This file records the concrete failures that repeatedly blocked small edits in
the shared workspace, so another agent can choose the working path on the first
attempt instead of rediscovering it.

## Observed failure modes

1. **Wrong shell for a Windows workspace.** Commands run with the shell set to
   Bash fail on Windows when they rely on PowerShell cmdlets or on PowerShell
   quoting rules. A PowerShell command such as `Get-Content` can be interpreted
   as an unknown Bash executable. Use one shell consistently and match its
   syntax.
2. **Quoted one-liners get split.** `node --test ...`, `npm ...`, and paths with
   spaces or nested quotes were observed arriving as a single executable name.
   Avoid passing complex quoted one-liners through the outer command wrapper.
   Put the logic in a script file and execute the script.
3. **PowerShell execution policy blocks `.ps1`.** Local scripts are blocked
   unless invoked with an explicit execution-policy bypass. Prefer a short
   `python -c`/script or `node` invocation where possible; if a `.ps1` is
   required, invoke it with `powershell.exe -NoProfile -ExecutionPolicy Bypass
   -File <path>`.
4. **The local `apply_patch` wrapper is broken.** The wrapper exists, but its
   target `apply_patch.exe` is missing. Do not keep retrying it. Use an explicit
   UTF-8 edit script plus `git diff --check`.
5. **Text-format patches are not unified diffs.** A custom `*** Begin Patch`
   block passed to `git apply` is rejected. `git apply` requires standard
   unified diff syntax, and the safest small edit is usually a byte-preserving
   Python replacement with an assertion that the old text exists.
6. **Windows default encoding can corrupt Chinese text.** Reading a UTF-8 file
   without specifying encoding can display or rewrite `—` as mojibake. Always
   read/write with explicit `utf-8` (or `utf-8-sig` only when a BOM is known to
   exist) and verify the resulting diff.

## Recommended deterministic edit workflow

1. Read the exact target lines first and confirm the current text.
2. Write a small temporary script in the workspace or `%TEMP%` that reads with
   `encoding="utf-8"`, asserts the old substring exists, replaces it exactly
   once, and writes back with `newline="\n"`.
3. Run `git diff --check` and `git diff -- <file>` immediately.
4. Run the narrowest relevant test, then the ledger gate before committing.
5. Stage only the files for the current task. Never use `git add -A`.

## Rules added to this repository

- Use the same shell family as the environment (`powershell` for this
  workspace) and avoid cross-shell command substitution.
- Prefer a script file over long quoted command strings.
- Preserve UTF-8 explicitly; do not accept a diff that contains `鈥` or other
  replacement text.
- Do not retry a broken wrapper; switch to the documented working path and
  record the evidence.