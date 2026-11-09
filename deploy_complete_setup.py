#!/usr/bin/env python3
"""Complete server setup: upload all files, install dependencies, configure environment."""

import os
import paramiko
import sys
from pathlib import Path

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']
REMOTE_DIR = "/app/msgflowtrading"
LOCAL_DIR = Path(__file__).parent.resolve()

def deploy():
    print(f"Connecting to {SERVER_HOST}...")
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)

    # Ensure directory exists
    ssh.exec_command(f"mkdir -p {REMOTE_DIR}")

    sftp = ssh.open_sftp()

    # Upload all Python files
    print("\nUploading Python files...")
    py_files = [f for f in LOCAL_DIR.glob("*.py") if not f.name.startswith("tmp_") and not f.name.startswith("deploy_")]

    for py_file in py_files:
        remote_file = f"{REMOTE_DIR}/{py_file.name}"
        print(f"  {py_file.name}")
        sftp.put(str(py_file), remote_file)

    # Upload config file
    print("\nUploading config...")
    config_file = LOCAL_DIR / "sync_config.json"
    if config_file.exists():
        sftp.put(str(config_file), f"{REMOTE_DIR}/sync_config.json")
        print(f"  sync_config.json")

    # Upload requirements if exists
    requirements = LOCAL_DIR / "requirements.txt"
    if requirements.exists():
        sftp.put(str(requirements), f"{REMOTE_DIR}/requirements.txt")

    sftp.close()

    # Install Python dependencies
    print("\nInstalling Python dependencies...")
    commands = [
        "pip3 install --upgrade pip",
        "pip3 install requests psycopg2-binary Pillow",
    ]

    for cmd in commands:
        print(f"  {cmd}")
        stdin, stdout, stderr = ssh.exec_command(cmd)
        stdout.read()

    # Get DATABASE_URL from msgFlowWeb .env
    print("\nReading DATABASE_URL from msgFlowWeb server...")
    stdin, stdout, stderr = ssh.exec_command("cat /root/msgFlowWeb/.env | grep DATABASE_URL")
    db_url_line = stdout.read().decode('utf-8').strip()

    if db_url_line:
        # Add to systemd service environment
        print("Configuring environment variables in systemd service...")

        service_content = f"""[Unit]
Description=MsgFlow Dynamic Worker
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory={REMOTE_DIR}
Environment="MSGFLOW_API_BASE=https://msgflow.vip"
Environment="{db_url_line}"
ExecStart=/usr/bin/python3 {REMOTE_DIR}/msgflow_dynamic_worker.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
"""

        ssh.exec_command(f"cat > /etc/systemd/system/msgflow-dynamic-worker.service << 'EOF'\n{service_content}\nEOF")
        ssh.exec_command("systemctl daemon-reload")
        ssh.exec_command("systemctl restart msgflow-dynamic-worker")
        print("✓ Service updated with DATABASE_URL")

    # Run health check
    print("\n" + "="*60)
    print("Running health check...")
    print("="*60 + "\n")

    stdin, stdout, stderr = ssh.exec_command(f"cd {REMOTE_DIR} && python3 health_check.py")
    print(stdout.read().decode('utf-8'))

    ssh.close()
    print("\n✓ Complete deployment finished")

if __name__ == "__main__":
    deploy()
