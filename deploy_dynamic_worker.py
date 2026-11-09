#!/usr/bin/env python3
"""Deploy dynamic worker to Tencent Cloud server."""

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

    # Ensure directory exists
    print(f"Ensuring {REMOTE_DIR} exists...")
    stdin, stdout, stderr = ssh.exec_command(f"mkdir -p {REMOTE_DIR}")
    stdout.read()

    sftp = ssh.open_sftp()

    # Upload dynamic worker
    local_worker = Path(__file__).parent / "msgflow_dynamic_worker.py"
    remote_worker = f"{REMOTE_DIR}/msgflow_dynamic_worker.py"
    print(f"Uploading {local_worker.name}...")
    sftp.put(str(local_worker), remote_worker)

    # Make executable
    ssh.exec_command(f"chmod +x {remote_worker}")

    # Create systemd service for dynamic worker
    service_content = f"""[Unit]
Description=MsgFlow Dynamic Worker
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory={REMOTE_DIR}
Environment="MSGFLOW_API_BASE=https://msgflow.vip"
ExecStart=/usr/bin/python3 {REMOTE_DIR}/msgflow_dynamic_worker.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
"""

    print("Creating systemd service...")
    stdin, stdout, stderr = ssh.exec_command(f"cat > /etc/systemd/system/msgflow-dynamic-worker.service << 'EOF'\n{service_content}\nEOF")
    stdout.read()

    # Stop cron-based worker and start dynamic worker
    print("Stopping old cron job...")
    ssh.exec_command("crontab -l | grep -v msgflowtrading.py | crontab -")

    print("Reloading systemd and starting dynamic worker...")
    ssh.exec_command("systemctl daemon-reload")
    ssh.exec_command("systemctl enable msgflow-dynamic-worker")
    ssh.exec_command("systemctl restart msgflow-dynamic-worker")

    # Check status
    stdin, stdout, stderr = ssh.exec_command("systemctl status msgflow-dynamic-worker --no-pager")
    status_output = stdout.read().decode('utf-8')
    print("\nService status:")
    print(status_output)

    sftp.close()
    ssh.close()

    print("\n✓ Deployment complete!")
    print("View logs: ssh root@43.133.197.160 'journalctl -u msgflow-dynamic-worker -f'")

if __name__ == "__main__":
    deploy()
