#!/usr/bin/env python3
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password="Xulx1108")

check_script = """
python3 -c "
import psycopg2
conn = psycopg2.connect('postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow')
cur = conn.cursor()

# Find 壹霆 channel
cur.execute(\\\"SELECT id, name FROM channels WHERE name LIKE '%壹霆%' LIMIT 1\\\")
channel = cur.fetchone()
if channel:
    print(f'Channel: {channel[1]} ({channel[0]})')

    # Count messages with images
    cur.execute(\\\"SELECT COUNT(*) FROM messages WHERE channel_id = %s AND images IS NOT NULL AND images != '[]' AND created_at > NOW() - INTERVAL '24 hours'\\\", (channel[0],))
    print(f'Messages with images (24h): {cur.fetchone()[0]}')

    # Count messages needing OCR
    cur.execute(\\\"SELECT COUNT(*) FROM messages WHERE channel_id = %s AND images IS NOT NULL AND images != '[]' AND ocr_text IS NULL AND created_at > NOW() - INTERVAL '24 hours'\\\", (channel[0],))
    print(f'Messages needing OCR: {cur.fetchone()[0]}')

    # Sample a message
    cur.execute(\\\"SELECT message_id, created_at FROM messages WHERE channel_id = %s AND images IS NOT NULL AND images != '[]' AND created_at > NOW() - INTERVAL '24 hours' ORDER BY created_at DESC LIMIT 1\\\", (channel[0],))
    msg = cur.fetchone()
    if msg:
        print(f'Latest image message: {msg[0]} at {msg[1]}')

conn.close()
"
"""

stdin, stdout, stderr = ssh.exec_command(check_script)
print(stdout.read().decode('utf-8'))
err = stderr.read().decode('utf-8')
if err:
    print("Error:", err)

ssh.close()
