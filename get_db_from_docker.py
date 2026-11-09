#!/usr/bin/env python3
"""Get DATABASE_URL from docker or running services."""
import os
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【从运行环境获取 DATABASE_URL】\n")

# 1. Check docker-compose if msgFlowWeb runs in docker
stdin, stdout, stderr = ssh.exec_command("find /opt/msgflow -name 'docker-compose.yml' 2>/dev/null")
compose_file = stdout.read().decode('utf-8').strip()
if compose_file:
    print(f"1. 找到 docker-compose: {compose_file}")
    stdin, stdout, stderr = ssh.exec_command(f"grep -A5 'DATABASE_URL' {compose_file}")
    print(stdout.read().decode('utf-8'))

# 2. Build DATABASE_URL from POSTGRES_PASSWORD in msgflowweb.env
stdin, stdout, stderr = ssh.exec_command("grep '^POSTGRES_PASSWORD=' /opt/msgflow/msgflowweb.env")
pg_pass = stdout.read().decode('utf-8').strip()
if pg_pass:
    password = pg_pass.split('=', 1)[1]
    db_url = f"DATABASE_URL=postgresql://msgflow:{password}@localhost:5432/msgflow"
    print(f"\n2. 构建 DATABASE_URL (从 POSTGRES_PASSWORD):")
    print(f"   {db_url[:80]}...")

    # Apply it
    ssh.exec_command(f"echo '{db_url}' > /app/msgflowtrading/.env")[1].read()
    print("\n3. 已配置到 /app/msgflowtrading/.env")

    # Test connection
    test = f"""python3 -c "import psycopg2; conn = psycopg2.connect('postgresql://msgflow:{password}@localhost:5432/msgflow'); print('✓ 连接成功'); conn.close()" """
    stdin, stdout, stderr = ssh.exec_command(test)
    print(f"\n4. 测试: {stdout.read().decode('utf-8').strip()}")

    # Restart worker
    ssh.exec_command("systemctl restart msgflow-dynamic-worker")[1].read()
    print("\n5. Worker 已重启")
    time.sleep(20)

    # Check OCR
    stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '25 seconds ago' --no-pager | grep BATCH_SUMMARY | tail -1")
    print("\n6. 最新批次:")
    print(stdout.read().decode('utf-8'))

# Cleanup
ssh.exec_command("cd /app/msgflowtrading && rm -f get_db_from_docker.py quick_fix_db.py apply_correct_db_url.py")[1].read()
ssh.close()
print("\n✓ 完成")
