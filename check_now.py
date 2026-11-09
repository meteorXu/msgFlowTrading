import os
import paramiko

client = paramiko.SSHClient()
client.set_missing_host_key_checking_policy = paramiko.AutoAddPolicy()
client.connect('msgflow.vip', username='root', password=os.environ['MSG_SSH_PASSWORD'], timeout=15)

# Check OCR processes
stdin, stdout, stderr = client.exec_command('ps aux | grep "[p]ython.*ocr_queue_consumer" | wc -l')
print(f'OCR 进程数: {stdout.read().decode().strip()}')

# Check latest logs
stdin, stdout, stderr = client.exec_command('tail -20 /app/msgflowtrading/logs/ocr_queue_consumer_2026-10-16_01of03.log 2>/dev/null')
logs = stdout.read().decode().strip()
has_powershell_error = 'powershell' in logs.lower()
has_activity = 'draining' in logs or 'download' in logs

print(f'\n日志状态:')
print(f'  有 PowerShell 错误: {"是" if has_powershell_error else "否"}')
print(f'  有处理活动: {"是" if has_activity else "否"}')

if logs:
    print(f'\n最新日志片段:')
    for line in logs.split('\n')[-8:]:
        if line.strip():
            marker = '❌' if 'powershell' in line.lower() else '✓' if 'success' in line.lower() else '•'
            print(f'{marker} {line[:100]}')

# Check batch summary
stdin, stdout, stderr = client.exec_command('tail -50 /app/msgflowtrading/logs/msgflowtrading.log 2>/dev/null | grep "BATCH_SUMMARY" | tail -1')
batch = stdout.read().decode().strip()
if batch:
    print(f'\n最新批次: {batch}')

client.close()
