#!/bin/bash
ssh root@msgflow.vip << 'REMOTE'
echo "=== OCR Consumer Process Count ==="
ps aux | grep -c "ocr_queue_consumer" || echo "0"

echo -e "\n=== Latest OCR Logs (Shard 1) ==="
tail -30 /root/msgflowtrading/logs/ocr_queue_consumer_01of03.log 2>/dev/null | grep -E "(started|another shard|batch|OCR|success|image)" | tail -15

echo -e "\n=== Latest OCR Logs (Shard 2) ==="
tail -30 /root/msgflowtrading/logs/ocr_queue_consumer_02of03.log 2>/dev/null | grep -E "(started|another shard|batch|OCR|success|image)" | tail -10

echo -e "\n=== Lease Files ==="
ls -la /root/msgflowtrading/*.lease.json 2>/dev/null | wc -l
REMOTE
