#!/usr/bin/env python3
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password=os.environ['MSG_SSH_PASSWORD'])

script = """#!/usr/bin/env python3
import sys
sys.path.insert(0, '/app/msgflowtrading')
from msgflowtrading import get_db

conn = get_db()
print('=== 最近24小时消息 ===')
cursor = conn.execute("SELECT COUNT(*) FROM messages WHERE createdAt > datetime('now', '-24 hours')")
print(f"总消息: {cursor.fetchone()[0]}")

cursor = conn.execute("SELECT COUNT(*) FROM messages WHERE createdAt > datetime('now', '-24 hours') AND imageKeys IS NOT NULL AND imageKeys != '[]'")
print(f"带图片: {cursor.fetchone()[0]}")

print('\\n=== OCR队列状态 ===')
cursor = conn.execute("SELECT status, COUNT(*) FROM ocr_queue GROUP BY status")
rows = cursor.fetchall()
if rows:
    for row in rows:
        print(f"{row[0]}: {row[1]}")
else:
    print("OCR队列为空")

print('\\n=== 最近OCR ===')
cursor = conn.execute("SELECT messageId, status, createdAt FROM ocr_queue ORDER BY createdAt DESC LIMIT 3")
for row in cursor.fetchall():
    print(f"{row[0][:40]} {row[1]} {row[2]}")
"""

sftp = ssh.open_sftp()
with sftp.open('/tmp/db_check.py', 'w') as f:
    f.write(script)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('python3 /tmp/db_check.py')
print(stdout.read().decode())
err = stderr.read().decode()
if err:
    print('stderr:', err)

ssh.close()
