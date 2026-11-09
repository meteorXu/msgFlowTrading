#!/usr/bin/env python3
"""Deploy cross-platform fixes to server and run health check."""

import os
import paramiko
import sys
from pathlib import Path

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']
REMOTE_DIR = "/app/msgflowtrading"

def deploy():
    print(f"Connecting to {SERVER_HOST}...")

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)

    sftp = ssh.open_sftp()

    # Upload files
    files = [
        "ocr_image_pipeline.py",
        "image_compress_crossplatform.py",
        "health_check.py",
    ]

    for filename in files:
        local_file = Path(__file__).parent / filename
        remote_file = f"{REMOTE_DIR}/{filename}"
        print(f"Uploading {filename}...")
        sftp.put(str(local_file), remote_file)

    # Install Pillow for image compression
    print("\nInstalling Pillow...")
    stdin, stdout, stderr = ssh.exec_command("pip3 install Pillow")
    stdout.read()

    # Run health check
    print("\n" + "="*60)
    print("Running health check on server...")
    print("="*60 + "\n")

    stdin, stdout, stderr = ssh.exec_command(f"cd {REMOTE_DIR} && python3 health_check.py")
    output = stdout.read().decode('utf-8')
    error = stderr.read().decode('utf-8')

    print(output)
    if error:
        print("STDERR:", error)

    # Check worker status
    print("\n" + "="*60)
    print("Checking dynamic worker status...")
    print("="*60 + "\n")

    stdin, stdout, stderr = ssh.exec_command("systemctl status msgflow-dynamic-worker --no-pager -l")
    print(stdout.read().decode('utf-8'))

    # Get recent logs
    print("\n" + "="*60)
    print("Recent worker logs (last 20 lines)...")
    print("="*60 + "\n")

    stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 20 --no-pager")
    print(stdout.read().decode('utf-8'))

    sftp.close()
    ssh.close()

    print("\n✓ Deployment and health check complete")

if __name__ == "__main__":
    deploy()
