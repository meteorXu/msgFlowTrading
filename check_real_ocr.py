#!/usr/bin/env python3
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

# Check last 100 lines for OCR activity
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 100 --no-pager | grep -E 'OCR|consumer|BATCH_SUMMARY'")
print(stdout.read().decode('utf-8'))

ssh.close()
