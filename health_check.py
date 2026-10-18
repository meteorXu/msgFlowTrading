#!/usr/bin/env python3
"""Complete health check for msgflowtrading system."""

import json
import os
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
IS_WINDOWS = sys.platform == "win32"

CHECKS = []


def check(name):
    def decorator(func):
        CHECKS.append((name, func))
        return func
    return decorator


@check("Python environment")
def check_python():
    print(f"  Python: {sys.version}")
    return True


@check("Required Python packages")
def check_packages():
    required = [("requests", "requests"), ("psycopg2", "psycopg2")]
    optional = [("PIL", "Pillow")]

    for import_name, display_name in required:
        try:
            __import__(import_name)
            print(f"  ✓ {display_name}")
        except ImportError:
            print(f"  ✗ {display_name} (REQUIRED)")
            return False

    for import_name, display_name in optional:
        try:
            __import__(import_name)
            print(f"  ✓ {display_name}")
        except ImportError:
            print(f"  ⚠ {display_name} (optional, image compression on Linux)")

    return True


@check("lark-cli installation")
def check_lark_cli():
    cmd = "lark-cli.cmd" if IS_WINDOWS else "lark-cli"
    try:
        result = subprocess.run(
            [cmd, "--version"],
            capture_output=True,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0,
        )
        if result.returncode == 0:
            print(f"  ✓ lark-cli found")
            return True
        else:
            print(f"  ✗ lark-cli not working")
            return False
    except Exception as e:
        print(f"  ✗ lark-cli not found: {e}")
        return False


@check("lark-cli authentication")
def check_lark_auth():
    from lark_client import run_lark
    result = run_lark("GET", "/im/v1/chats", timeout=10)
    if result.get("code") == 0:
        print(f"  ✓ lark-cli authenticated")
        return True
    else:
        print(f"  ✗ lark-cli auth failed: {result.get('msg')}")
        return False


@check("Database connection")
def check_database():
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        print(f"  ✗ DATABASE_URL not set")
        return False

    try:
        import psycopg2
        conn = psycopg2.connect(db_url)
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM \"Channel\"")
        count = cursor.fetchone()[0]
        cursor.close()
        conn.close()
        print(f"  ✓ Database connected ({count} channels)")
        return True
    except Exception as e:
        print(f"  ✗ Database connection failed: {e}")
        return False


@check("Config file")
def check_config():
    config_file = BASE_DIR / "sync_config.json"
    if not config_file.exists():
        print(f"  ✗ sync_config.json not found")
        return False

    try:
        config = json.loads(config_file.read_text())
        channels = config.get("channels", [])
        print(f"  ✓ Config loaded ({len(channels)} channels)")
        return True
    except Exception as e:
        print(f"  ✗ Config parse failed: {e}")
        return False


@check("Image compression (cross-platform)")
def check_image_compression():
    if IS_WINDOWS:
        print(f"  ✓ Windows: PowerShell + System.Drawing")
        return True

    try:
        from PIL import Image
        print(f"  ✓ Linux: Pillow available for compression")
        return True
    except ImportError:
        print(f"  ⚠ Linux: Pillow not installed")
        print(f"    Run: pip3 install Pillow")
        return False


@check("OCR API endpoint")
def check_ocr_api():
    ocr_url = os.environ.get("OCR_API_URL")
    if not ocr_url:
        print(f"  ⚠ OCR_API_URL not set (using default)")
    else:
        print(f"  ✓ OCR_API_URL: {ocr_url}")
    return True


@check("Settings API (dynamic interval)")
def check_settings_api():
    import requests
    api_base = os.environ.get("MSGFLOW_API_BASE", "https://msgflow.vip")
    settings_url = f"{api_base}/api/admin/settings"

    try:
        response = requests.get(settings_url, timeout=10)
        if response.status_code == 200:
            settings = response.json()
            interval = settings.get("fetch_interval_seconds", "300")
            print(f"  ✓ Settings API accessible (interval: {interval}s)")
            return True
        else:
            print(f"  ✗ Settings API returned {response.status_code}")
            return False
    except Exception as e:
        print(f"  ✗ Settings API failed: {e}")
        return False


def main():
    print("=" * 60)
    print("MsgFlow Health Check")
    print("=" * 60)
    print(f"Platform: {sys.platform}")
    print(f"Working directory: {BASE_DIR}")
    print()

    results = []
    for name, check_func in CHECKS:
        print(f"[{name}]")
        try:
            result = check_func()
            results.append((name, result))
        except Exception as e:
            print(f"  ✗ Error: {e}")
            results.append((name, False))
        print()

    print("=" * 60)
    print("Summary")
    print("=" * 60)

    passed = sum(1 for _, result in results if result)
    total = len(results)

    for name, result in results:
        status = "✓ PASS" if result else "✗ FAIL"
        print(f"{status}: {name}")

    print()
    print(f"Result: {passed}/{total} checks passed")

    if passed == total:
        print("✓ All checks passed - system ready")
        return 0
    else:
        print("✗ Some checks failed - review errors above")
        return 1


if __name__ == "__main__":
    sys.exit(main())
