#!/usr/bin/env python3
"""Check server status: interval configuration and OCR logs."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【服务器状态检查】\n")

# 1. Check if worker is running and reading settings
print("1. Worker 进程状态:")
stdin, stdout, stderr = ssh.exec_command("ps aux | grep msgflow_dynamic_worker | grep -v grep")
print(stdout.read().decode('utf-8'))

# 2. Check recent worker logs for interval changes
print("\n2. Worker 最近日志 (查看间隔配置):")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 50 --no-pager")
logs = stdout.read().decode('utf-8')
print(logs)

# 3. Check if worker can reach settings API
print("\n3. 测试 Settings API 访问:")
stdin, stdout, stderr = ssh.exec_command("curl -s https://msgflow.vip/api/admin/settings")
print(stdout.read().decode('utf-8')[:200])

# 4. Check DATABASE_URL configuration
print("\n\n4. DATABASE_URL 配置:")
stdin, stdout, stderr = ssh.exec_command("cat /app/msgflowtrading/.env")
env_content = stdout.read().decode('utf-8')
print(env_content[:80] + "..." if len(env_content) > 80 else env_content)

# 5. Test database connection
print("\n5. 测试数据库连接:")
test_db = """
python3 -c "
import os
with open('/app/msgflowtrading/.env') as f:
    for line in f:
        if line.startswith('DATABASE_URL='):
            db_url = line.strip().split('=', 1)[1]
            break
try:
    import psycopg2
    conn = psycopg2.connect(db_url)
    print('数据库连接成功')
    conn.close()
except ImportError:
    print('ERROR: psycopg2 未安装')
except Exception as e:
    print(f'ERROR: {e}')
"
"""
stdin, stdout, stderr = ssh.exec_command(test_db)
print(stdout.read().decode('utf-8'))
error = stderr.read().decode('utf-8')
if error:
    print(f"STDERR: {error}")

# 6. Check if msgflowtrading.py has database access
print("\n6. 检查 OCR 相关日志:")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '10 minutes ago' --no-pager | grep -E 'OCR|image|compress' | tail -20")
ocr_logs = stdout.read().decode('utf-8').strip()
print(ocr_logs if ocr_logs else "未找到 OCR 相关日志")

ssh.close()
