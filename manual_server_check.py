#!/usr/bin/env python3
"""Manual server diagnostic and fix."""
import os
import paramiko

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)

print("="*60)
print("1. Checking psycopg2 installation")
print("="*60)
stdin, stdout, stderr = ssh.exec_command("python3 -c 'import psycopg2; print(psycopg2.__version__)'")
print(stdout.read().decode('utf-8'))
print(stderr.read().decode('utf-8'))

print("\n" + "="*60)
print("2. Checking Pillow installation")
print("="*60)
stdin, stdout, stderr = ssh.exec_command("python3 -c 'from PIL import Image; print(Image.__version__)'")
print(stdout.read().decode('utf-8'))
print(stderr.read().decode('utf-8'))

print("\n" + "="*60)
print("3. Checking DATABASE_URL in environment")
print("="*60)
stdin, stdout, stderr = ssh.exec_command("cat /root/msgFlowWeb/.env | grep DATABASE_URL")
db_url = stdout.read().decode('utf-8').strip()
print(f"Found: {db_url[:50]}...")

print("\n" + "="*60)
print("4. Fixing sync_config.json UTF-8 BOM issue")
print("="*60)
stdin, stdout, stderr = ssh.exec_command("""
cd /app/msgflowtrading
python3 << 'EOF'
import json
with open('sync_config.json', 'rb') as f:
    raw = f.read()
if raw.startswith(b'\xef\xbb\xbf'):
    print('BOM detected, removing...')
    raw = raw[3:]
    with open('sync_config.json', 'wb') as f:
        f.write(raw)
    print('Fixed!')
else:
    print('No BOM found')
json.loads(raw.decode('utf-8'))
print('Config valid')
EOF
""")
print(stdout.read().decode('utf-8'))

print("\n" + "="*60)
print("5. Checking worker logs for actual errors")
print("="*60)
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 50 --no-pager | grep -i error")
logs = stdout.read().decode('utf-8')
if logs.strip():
    print(logs)
else:
    print("No error messages in logs")

print("\n" + "="*60)
print("6. Testing msgflow run manually")
print("="*60)
stdin, stdout, stderr = ssh.exec_command(f"""
cd /app/msgflowtrading
export {db_url}
timeout 30 python3 msgflowtrading.py 2>&1 | tail -20
""")
print(stdout.read().decode('utf-8'))

ssh.close()
