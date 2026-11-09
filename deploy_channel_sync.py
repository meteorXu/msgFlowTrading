#!/usr/bin/env python3
"""Deploy channel sync functionality to server."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【Deploy Channel Sync】\n")

# 1. Upload sync script to server
print("1. Uploading sync_channels_from_web.py...")
with open("sync_channels_from_web.py", "r", encoding="utf-8") as f:
    script_content = f.read()

ssh.exec_command(f"cat > /app/msgflowtrading/sync_channels_from_web.py << 'EOF'\n{script_content}\nEOF")[1].read()
ssh.exec_command("chmod +x /app/msgflowtrading/sync_channels_from_web.py")[1].read()
print("✓ Script uploaded")

# 2. Test the sync
print("\n2. Testing sync from Web API...")
stdin, stdout, stderr = ssh.exec_command("cd /app/msgflowtrading && python3 sync_channels_from_web.py")
print(stdout.read().decode('utf-8'))
error = stderr.read().decode('utf-8')
if error:
    print("STDERR:", error)

# 3. Show config preview
print("\n3. Preview of synced config (first 30 lines):")
stdin, stdout, stderr = ssh.exec_command("head -30 /app/msgflowtrading/sync_config.json")
print(stdout.read().decode('utf-8'))

# 4. Setup cron job to auto-sync every hour
print("\n4. Setting up hourly auto-sync cron job...")
cron_line = "17 * * * * cd /app/msgflowtrading && /usr/bin/python3 sync_channels_from_web.py >> /var/log/msgflow-sync.log 2>&1"
ssh.exec_command(f"(crontab -l 2>/dev/null | grep -v sync_channels_from_web.py; echo '{cron_line}') | crontab -")[1].read()
print("✓ Cron job added (runs at :17 every hour)")

# 5. Verify cron
print("\n5. Current crontab:")
stdin, stdout, stderr = ssh.exec_command("crontab -l | grep msgflow")
print(stdout.read().decode('utf-8'))

ssh.close()

print("\n✓ Channel sync deployed!")
print("\nUsage:")
print("  - Channels are now auto-synced hourly from https://msgflow.vip")
print("  - Manual sync: ssh root@43.133.197.160 'cd /app/msgflowtrading && python3 sync_channels_from_web.py'")
print("  - View logs: ssh root@43.133.197.160 'tail -20 /var/log/msgflow-sync.log'")
