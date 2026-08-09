# msgFlowWeb 定时任务部署指南（Debian / 腾讯云）

本指南把 `msgFlowWeb` 的 4 个 cron 路由（`brief` / `research-digest` / `wordcloud` / `media-summaries`）从"没有调度方"补到"Debian cron 准点跑"。

部署完会得到：

- `/etc/cron.d/msgflow-cron` —— 系统 crontab，工作日 8:30 / 9:00 / 18:30，并且 research-digest / media-summaries 每小时触发
- `/opt/msgflow-cron/run.sh` —— 通用触发器（带日志 / 鉴权 / 超时 / 失败检测）
- `/etc/msgflow-cron.secret` —— Bearer token，权限 600
- `/var/log/msgflow-cron.log` —— 全部历史记录

---

## 1. 前置条件

在跑部署之前，**逐条确认**：

| # | 项 | 验证命令 |
|---|----|---------|
| 1 | 域名已解析到本机 | `nslookup www.msgflow.vip` 应返回腾讯云 IP（如 `43.133.*.*`） |
| 2 | 本机能访问 `https://www.msgflow.vip/api/cron/brief` | `curl -I https://www.msgflow.vip/api/cron/brief` 应 401 而不是超时 / connection refused |
| 3 | Next.js 服务在跑（`pm2 status` 或 `systemctl status msgflowweb`） | 状态 running |
| 4 | `msgFlowWeb/.env.production` 里有 `CRON_SECRET` 或 `INGEST_SECRET` | `grep -E "^CRON_SECRET=\|^INGEST_SECRET=" .env.production` 应有非空值 |
| 5 | Prisma 已对新 DB 跑过 migrate | `npx prisma migrate status`（在 `msgFlowWeb/` 下）应为 up to date |
| 6 | 服务器装好 `curl` 和 `jq` | `curl --version && jq --version` |
| 7 | 时区是 `Asia/Shanghai` | `date` + `cat /etc/timezone` |

> 1-5 是"通了再部署"，6-7 是"工具齐了再部署"。任意一条不过都会在第 4 步首次验证时翻车。

---

## 2. 文件清单

本目录的 4 个文件：

```
deploy/debian-cron/
├── README.md              ← 你正在读的
├── run.sh                 ← /opt/msgflow-cron/run.sh 的源
├── msgflow-cron.cron      ← /etc/cron.d/msgflow-cron 的源
└── secrets.example        ← /etc/msgflow-cron.secret 的填写说明
```

---

## 3. 部署步骤

### 3.1 上传文件到服务器

从 Windows 推送到 Debian（任选一种）：

**方式 A：scp（如果 Windows 有 OpenSSH）**
```powershell
scp D:\msgflow\msgflowtrading\deploy\debian-cron\run.sh            root@<server-ip>:/tmp/
scp D:\msgflow\msgflowtrading\deploy\debian-cron\msgflow-cron.cron  root@<server-ip>:/tmp/
```

**方式 B：复制粘贴**（简单粗暴，但容易出错）
- 用 `cat` 打开 `run.sh` 和 `msgflow-cron.cron`
- 在 Debian 的 SSH session 里 `nano` 创建对应文件，粘贴进去

### 3.2 在服务器上放置文件

```bash
# 创建部署目录
mkdir -p /opt/msgflow-cron
cp /tmp/run.sh /opt/msgflow-cron/run.sh
chmod 755 /opt/msgflow-cron/run.sh

# 安装 crontab
cp /tmp/msgflow-cron.cron /etc/cron.d/msgflow-cron
chmod 644 /etc/cron.d/msgflow-cron
chown root:root /etc/cron.d/msgflow-cron  # 必须是 root,否则 cron 1 分钟内自动忽略
```

### 3.3 写入 secret

**关键：secret 必须从 `msgFlowWeb/.env.production` 复制，且只能 root 读。**

```bash
# 把 <在 .env.production 里看到的 CRON_SECRET 值> 粘进 echo
echo 'CRON_SECRET_VALUE_HERE' > /etc/msgflow-cron.secret
chmod 600 /etc/msgflow-cron.secret
chown root:root /etc/msgflow-cron.secret
```

验证：
```bash
ls -l /etc/msgflow-cron.secret
# 应输出: -rw------- 1 root root <size> ... /etc/msgflow-cron.secret
```

### 3.4 创建日志文件（确保能写）

```bash
touch /var/log/msgflow-cron.log
chmod 644 /var/log/msgflow-cron.log
chown root:root /var/log/msgflow-cron.log
```

### 3.5 验证 cron 已加载

```bash
# 列出 cron.d 里所有任务,确认 msgflow-cron 在里面
ls -l /etc/cron.d/

# 检查 cron daemon 状态
systemctl status cron
```

`msgflow-cron` 文件若 owner 不是 root，**cron 会在 1 分钟内悄悄忽略它**，不会有任何报错 —— 这是常见坑。

---

## 4. 首次验证

### 4.1 手动跑一次（不等调度时间）

```bash
/opt/msgflow-cron/run.sh brief force=1
```

期望输出（写到 `/var/log/msgflow-cron.log`）：
```
[2026-06-10 09:15:00+0800] -> brief (force=1)
[2026-06-10 09:16:23+0800] brief OK dur=83s true | model=PaddlePaddle/PaddleOCR-VL-1.5 | err=-
```

看到 `OK` + 有 `model` 字段 = 通。

看到 `FAIL http=401` = secret 不对或路由鉴权 header 写错。
看到 `FAIL http=500` + 错误描述 = 服务端异常，看 `msgflowweb` 的日志。
看到 `ERROR: cannot read /etc/msgflow-cron.secret` = 权限不对。

### 4.2 强制让 cron 立即触发

不想等 8:30？可以临时把 crontab 改成 1 分钟后：
```bash
# 把当前时间加 1 分钟, 例如现在是 09:15
echo "16 9 * * * root /opt/msgflow-cron/run.sh brief force=1 >> /var/log/msgflow-cron.log 2>&1" > /etc/cron.d/msgflow-cron-test
chmod 644 /etc/cron.d/msgflow-cron-test
# 1 分钟后看 /var/log/msgflow-cron.log 是否多了 1 行
# 验证完删除:
rm /etc/cron.d/msgflow-cron-test
```

### 4.3 等真到调度时间再看一次

`grep msgflow /var/log/syslog` 应该看到 cron 触发的记录。

---

## 5. 日常运维

### 查看日志

```bash
# 实时跟踪
tail -f /var/log/msgflow-cron.log

# 看今天的 brief 跑了多少次
grep "$(date +%Y-%m-%d)" /var/log/msgflow-cron.log | grep brief

# 看最近一次失败
grep FAIL /var/log/msgflow-cron.log | tail -5
```

### 手动触发（不等调度时间）

```bash
# 强制重生成 brief
/opt/msgflow-cron/run.sh brief force=1

# 只读缓存(不调 LLM,快)
/opt/msgflow-cron/run.sh brief force=0

# 智库聚合
/opt/msgflow-cron/run.sh research-digest force=1
```

### 修改调度

直接编辑 `/etc/cron.d/msgflow-cron`，cron 每分钟会重新加载它（不用重启 cron daemon）。

### 轮换 secret

```bash
# 1. 在 msgFlowWeb/.env.production 生成新 secret (openssl rand -hex 32)
NEW=$(openssl rand -hex 32)
echo $NEW > /etc/msgflow-cron.secret
chmod 600 /etc/msgflow-cron.secret

# 2. 在 msgFlowWeb/.env.production 同步更新(注意: rotate 要先在 msgFlowWeb 重启,否则旧 secret 还在生效)
#    然后再更新 /etc/msgflow-cron.secret, 否则会有 401

# 3. 跑一次手动验证
/opt/msgflow-cron/run.sh brief force=0
```

### 添加新 cron 任务

1. 在 `msgFlowWeb/src/app/api/cron/<name>/route.ts` 写新路由
2. 在 `run.sh` 不需要改（已经是通用的）
3. 在 `/etc/cron.d/msgflow-cron` 加一行 `<minute> <hour> * * <dow> root /opt/msgflow-cron/run.sh <name> force=1 >> /var/log/msgflow-cron.log 2>&1`

---

## 6. 故障排查

| 现象 | 原因 | 排查 |
|------|------|------|
| 调度时间到点了但日志没新行 | crontab 文件 owner 不是 root | `ls -l /etc/cron.d/msgflow-cron` |
| `ERROR: cannot read /etc/msgflow-cron.secret` | 权限 > 600 或文件不存在 | `ls -l /etc/msgflow-cron.secret` |
| `FAIL http=401` | secret 不匹配 | 对比 `/etc/msgflow-cron.secret` 和 `msgFlowWeb/.env.production` 里的 `CRON_SECRET` |
| `FAIL http=500` + `error: ...` | LLM 调用失败 / DB 慢 | 看 `pm2 logs msgflowweb` 或 next.js 日志 |
| `FAIL http=000` + curl: (6) Could not resolve | DNS 不通 | `nslookup www.msgflow.vip` |
| `FAIL http=000` + curl: (28) Operation timed out | 网络慢 / LLM 慢 | `--max-time` 调大到 600（先看研究聚合单次耗时是否真有 320s+） |
| brief 写不进 cache | DB 写失败 | 看 Prisma 日志，常见是 `SystemSettings` 表 lock 冲突 |

---

## 7. 卸载

```bash
rm /etc/cron.d/msgflow-cron
rm -rf /opt/msgflow-cron
rm /etc/msgflow-cron.secret
# /var/log/msgflow-cron.log 视需要决定是否清
```

---

## 8. 附：当前的 cron 路由耗时参考

| 路由 | `maxDuration` | 何时重生成 | 备注 |
|------|--------------|-----------|------|
| `/api/cron/brief` | 180s | 工作日 08:30 / 09:00 | prompt > 32K chars 时走 map-reduce |
| `/api/cron/research-digest` | 300s | 每小时 | 固定过去 24 小时窗口，必然走 map-reduce，chunk 3 路并发 |
| `/api/cron/wordcloud` | （未声明，看默认） | 工作日 18:30 | 通常快 |
| `/api/cron/media-summaries` | （未声明） | 每小时 | force=0 走 cache 时秒回 |

> `run.sh` 默认 `--max-time 320`，对所有路由安全（research-digest 的 300s + 20s buffer）。
> 如有路由实际超过 320s，编辑 `run.sh` 顶部 `TIMEOUT` 环境变量。
