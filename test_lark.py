#!/usr/bin/env python3
import subprocess
import json
import sys

# Test 1: Simple get call
print("=== Test 1: Simple get call ===")
proc = subprocess.run(
    ["lark-cli", "api", "get", "/open-apis/im/v1/messages",
     "--params", "@C:\\temp\\nonexistent.json"],
    capture_output=True,
    creationflags=subprocess.CREATE_NO_WINDOW,
)

print(f"Return code: {proc.returncode}")
print(f"stdout: {proc.stdout!r}")
print(f"stderr: {proc.stderr!r}")
print(f"stdout decoded: {proc.stdout.decode('utf-8', errors='replace')}")
print(f"stderr decoded: {proc.stderr.decode('utf-8', errors='replace')}")

# Test 2: Try to parse
print("\n=== Test 2: Try to parse outputs ===")
out = proc.stdout.decode("utf-8", errors="replace").strip()
err = proc.stderr.decode("utf-8", errors="replace").strip()

if out:
    try:
        parsed = json.loads(out)
        print(f"stdout JSON: {parsed}")
    except Exception as e:
        print(f"Failed to parse stdout: {e}")

if err:
    try:
        parsed = json.loads(err)
        print(f"stderr JSON: {parsed}")
    except Exception as e:
        print(f"Failed to parse stderr: {e}")
        # Try line by line
        for line in err.split('\n'):
            if line.strip() and line.strip().startswith('{'):
                try:
                    parsed = json.loads(line)
                    print(f"Found JSON in line: {parsed}")
                    break
                except:
                    pass
