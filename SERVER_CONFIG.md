# 服务器配置信息

## 服务器连接
- **地址**: 43.133.197.160
- **用户**: root
- **密码**: Xulx1108

## 数据库配置
- **类型**: PostgreSQL (不是 SQLite)
- **连接信息**: 
  - Host: localhost
  - Port: 5432
  - Database: msgflow
  - User: msgflow
  - Password: SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc
- **DATABASE_URL**: `postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow`

## 服务路径
- **msgFlowWeb**: /opt/msgflow/msgFlowWeb
- **msgflowtrading**: /root/msgflowtrading
- **worker service**: msgflow-dynamic-worker (systemd)
- **webhook service**: msgflow-webhook (systemd, port 5000)

## 重要说明
1. `/root/msgflowtrading/msgflow.db` 是空文件 (0字节), 不应该使用
2. msgflowtrading 通过 `.env` 文件中的 `DATABASE_URL` 连接到 PostgreSQL
3. msgFlowWeb 和 msgflowtrading 共享同一个 PostgreSQL 数据库

## 最后更新
2026-10-16
