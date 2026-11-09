#!/usr/bin/env python3
"""Get actual DATABASE_URL from msgFlowWeb on server."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【获取正确的 DATABASE_URL】\n")

# 1. Check msgflowweb.env file found earlier
print("1. 检查 /opt/msgflow/msgflowweb.env:")
stdin, stdout, stderr = ssh.exec_command("cat /opt/msgflow/msgflowweb.env")
env_content = stdout.read().decode('utf-8')
print(env_content[:500])

# 2. Extract DATABASE_URL
for line in env_content.split('\n'):
    if line.startswith('DATABASE_URL='):
        db_url = line.strip()
        print(f"\n找到: {db_url[:80]}...")

        # 3. Apply to msgflowtrading
        print("\n2. 配置到 msgflowtrading/.env...")
        ssh.exec_command(f"echo '{db_url}' > /app/msgflowtrading/.env")[1].read()
        print("   ✓ 已配置")

        # 4. Test connection
        print("\n3. 测试连接:")
        test_cmd = f"""
python3 << 'EOF'
import psycopg2
try:
    conn = psycopg2.connect("{db_url.split('=', 1)[1]}")
    print("✓ 数据库连接成功")
    conn.close()
except Exception as e:
    print(f"✗ {e}")
EOF
"""
        stdin, stdout, stderr = ssh.exec_command(test_cmd)
        print(stdout.read().decode('utf-8'))

        # 5. Restart worker
        print("\n4. 重启 worker...")
        ssh.exec_command("systemctl restart msgflow-dynamic-worker")[1].read()
        print("   ✓ 已重启")
        break

ssh.close()
