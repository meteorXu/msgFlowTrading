#!/usr/bin/env python3
"""Backward-compatible entry point for Web Admin channel synchronization."""

import sys

from sync_channels_to_github import sync_channels_to_github


if __name__ == "__main__":
    try:
        success = sync_channels_to_github()
    except Exception as exc:
        print(f"[channel-sync] failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        success = False
    sys.exit(0 if success else 1)
