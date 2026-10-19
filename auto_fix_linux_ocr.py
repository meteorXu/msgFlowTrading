#!/usr/bin/env python3
"""
Auto-fix OCR on Linux server.
This script will be triggered by webhook deployment to automatically fix OCR issues.
"""

import subprocess
import sys

def run_command(cmd, description):
    """Run a shell command and print result."""
    print(f"\n{'='*60}")
    print(f"🔧 {description}")
    print(f"{'='*60}")
    try:
        result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=60)
        print(result.stdout)
        if result.stderr:
            print("STDERR:", result.stderr)
        return result.returncode == 0
    except Exception as e:
        print(f"❌ Error: {e}")
        return False

def main():
    print("="*80)
    print("🚀 Auto-fixing OCR on Linux")
    print("="*80)

    # Step 1: Check if Pillow is installed
    print("\n1️⃣ Checking Pillow installation...")
    cmd = "python3 -c 'from PIL import Image; print(\"Pillow OK:\", Image.__version__)'"
    has_pillow = run_command(cmd, "Check Pillow")

    # Step 2: Check if OpenCV is installed
    print("\n2️⃣ Checking OpenCV installation...")
    cmd = "python3 -c 'import cv2; print(\"OpenCV OK:\", cv2.__version__)'"
    has_cv2 = run_command(cmd, "Check OpenCV")

    # Step 3: Install missing libraries
    if not has_pillow or not has_cv2:
        print("\n3️⃣ Installing missing libraries...")
        run_command("pip3 install Pillow opencv-python-headless", "Install Pillow and OpenCV")

        # Verify installation
        print("\n4️⃣ Verifying installation...")
        run_command("python3 -c 'from PIL import Image; print(\"✅ Pillow:\", Image.__version__)'", "Verify Pillow")
        run_command("python3 -c 'import cv2; print(\"✅ OpenCV:\", cv2.__version__)'", "Verify OpenCV")
    else:
        print("\n✅ All dependencies already installed")

    # Step 4: Restart service
    print("\n5️⃣ Restarting msgflow-dynamic-worker...")
    run_command("systemctl restart msgflow-dynamic-worker", "Restart service")

    print("\n" + "="*80)
    print("✅ Auto-fix completed!")
    print("="*80)
    print("\nWait 30 seconds then check:")
    print("  journalctl -u msgflow-dynamic-worker --since '1 minute ago' | grep ocr_success")

    return 0

if __name__ == "__main__":
    sys.exit(main())
