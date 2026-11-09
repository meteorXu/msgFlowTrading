#!/usr/bin/env python3
"""Check OCR consumer startup and database connection."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【OCR Consumer 诊断】\n")

# 1. Check for OCR consumer errors
print("1. OCR Consumer 启动日志:")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '5 minutes ago' --no-pager | grep -E 'consumer|database|Connection'")
print(stdout.read().decode('utf-8'))

# 2. Test database connection with correct URL
print("\n2. 测试数据库连接:")
test_script = """
cd /app/msgflowtrading
python3 << 'PYEOF'
import os
with open('.env') as f:
    for line in f:
        if line.startswith('DATABASE_URL='):
            os.environ['DATABASE_URL'] = line.strip().split('=', 1)[1]
            break

try:
    import psycopg2
    conn = psycopg2.connect(os.environ['DATABASE_URL'])
    cur = conn.cursor()
    cur.execute('SELECT 1')
    print('✓ 数据库连接成功')
    conn.close()
except Exception as e:
    print(f'✗ 数据库连接失败: {e}')
PYEOF
"""
stdin, stdout, stderr = ssh.exec_command(test_script)
print(stdout.read().decode('utf-8'))

# 3. Check if DATABASE_URL is valid
print("\n3. 检查 DATABASE_URL 格式:")
stdin, stdout, stderr = ssh.exec_command("cat /app/msgflowtrading/.env")
print(stdout.read().decode('utf-8'))

# 4. Look for actual database on server
print("\n4. 查找数据库进程和配置:")
stdin, stdout, stderr = ssh.exec_command("ps aux | grep postgres | head -5")
print(stdout.read().decode('utf-8'))

ssh.close()
