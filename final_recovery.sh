#!/bin/bash
# 恢复配置并测试 OCR

echo "=== 1. 恢复配置文件 ==="
cp /opt/msgflow/msgflowtrading/sync_config.json /root/msgflowtrading/sync_config.json
cd /root/msgflowtrading
CHANNELS=$(python3 -c "import json; c=json.load(open('sync_config.json')); print(len(c.get('channels',[])))")
echo "配置: $CHANNELS 个频道"

echo -e "\n=== 2. 重启服务 ==="
systemctl restart msgflow-dynamic-worker
sleep 3
systemctl is-active msgflow-dynamic-worker

echo -e "\n=== 3. 查找壹霆消息并加入 OCR 队列 ==="
python3 << 'PYSCRIPT'
from sqlalchemy import create_engine, text
DATABASE_URL = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
engine = create_engine(DATABASE_URL)
with engine.connect() as conn:
    result = conn.execute(text('''
        SELECT m."messageId", m."createdAt"
        FROM messages m
        WHERE m."channelId" = 'cmqb1nnja000t9wilklpw15k4'
        AND m."createdAt" >= '2026-10-15 21:30:00'
        AND m."createdAt" <= '2026-10-15 21:45:00'
        AND m."imageKeys" IS NOT NULL
        AND m."imageKeys" != '[]'
        LIMIT 1
    '''))
    row = result.fetchone()
    if row:
        message_id = row[0]
        print(f'消息: {message_id} ({row[1]})')
        conn.execute(text('DELETE FROM ocr_queue WHERE "messageId" = :mid'), {'mid': message_id})
        conn.execute(text('INSERT INTO ocr_queue ("messageId", status, "createdAt", "updatedAt") VALUES (:mid, \'pending\', NOW(), NOW())'), {'mid': message_id})
        conn.commit()
        print('✓ 已加入 OCR 队列')
    else:
        print('未找到消息')
PYSCRIPT

echo -e "\n等待 15 秒让 OCR 处理..."
sleep 15

echo -e "\n=== 4. OCR 日志 ==="
journalctl -u msgflow-dynamic-worker --since '30 seconds ago' --no-pager | grep -iE 'OCR|download|image|complet' | tail -20
