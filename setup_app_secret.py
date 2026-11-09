#!/usr/bin/env python3
import os
import paramiko
import json

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

print("⚠️  需要 lark app 的 App Secret")
print("获取方法：")
print("1. 登录 https://open.feishu.cn/app")
print("2. 找到 app: cli_a9774b76dbb81ccb")
print("3. 凭证与基础信息 → App Secret")
print()

app_secret = input("请输入 App Secret: ").strip()

if not app_secret:
    print("未输入 App Secret，退出")
    exit(1)

# 修改后的配置
config = {
    "apps": [{
        "appId": "cli_a9774b76dbb81ccb",
        "appSecret": app_secret,  # 直接存储明文
        "brand": "feishu",
        "lang": "zh_cn",
        "defaultAs": "user",
        "users": [{
            "userOpenId": "ou_c997b4420efec6b614b129b65f5ab3e3",
            "userName": "徐浏新"
        }]
    }]
}

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)

print("\n上传配置...")
stdin, stdout, stderr = ssh.exec_command('cat > /root/.lark-cli/config.json')
stdin.write(json.dumps(config, indent=2))
stdin.channel.shutdown_write()
stdout.channel.recv_exit_status()

print("测试授权...")
stdin, stdout, stderr = ssh.exec_command('lark-cli auth login --scope "im:message.group_msg:get_as_user im:message.p2p_msg:get_as_user"')
result = stdout.read().decode('utf-8') + stderr.read().decode('utf-8')
print(result[:800])

ssh.close()
