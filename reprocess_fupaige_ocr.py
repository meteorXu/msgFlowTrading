#!/usr/bin/env python3
"""
重新处理复盘哥频道指定时间段的OCR文本
用于修复竖排格式问题
"""
import sys
import os
import subprocess
from datetime import datetime

# 复盘哥 channel UUID
FUPAIGE_UUID = '61f3b07d-4b5c-4012-9ebf-2e4e7311fe3e'

# 从OCR日志中提取的20:01-20:02处理的图片
IMAGE_KEYS = [
    'img_v3_0215h_bcd76cde-c865-43f0-989c-e0ebf2fffceg',
    'img_v3_0215h_b23a2fe1-5f67-4962-9427-fb699f76427g',
    'img_v3_0215h_53cff015-419e-4eb9-b3bf-d6dd80c3cbfg',
    'img_v3_0215h_ba0de55a-51d2-46df-bbe0-851566d3d5ag',
    'img_v3_0215h_901fa976-1da8-453d-a201-d9f5033b172g',
    'img_v3_0215h_ca7b5170-5cf5-49eb-bed5-5ebcae14b42g',
    'img_v3_0215h_21624c45-3824-49a5-bc1a-719c26dc422g',
    'img_v3_0215h_51732a25-6216-41e1-9d10-f1f030a3addg',
    'img_v3_0215h_1d5d69c9-1fb1-4226-9095-243a0424268g',
    'img_v3_0215h_3b90bccb-71dd-4790-9d51-c51bbf277c7g',
    'img_v3_0215h_5dfc9261-63de-4730-a6dd-a431b78b58cg',
    'img_v3_0215h_7b09c060-62f1-4b44-93d9-25e79e28cc6g',
    'img_v3_0215h_1d05565e-b0df-46bd-97ce-c759bfe512cg',
    'img_v3_0215h_67ec5803-003f-4d9c-a3ad-339ed983d61g',
    'img_v3_0215h_00ca624d-9230-4136-8359-0f6d1a88d26g',
    'img_v3_0215h_01bf0202-31bd-43f1-9abe-7bbe8628cc3g',
    'img_v3_0215h_e11b8eec-fcb0-43e0-8376-8bd2bc4c9b7g',
    'img_v3_0215h_580257c0-a829-42d1-a8b0-e088de8b94ag',
    'img_v3_0215h_1dcfc3cb-7463-4dee-9943-b1cef524ce6g',
    'img_v3_0215h_65c37660-d240-4ecf-a592-60761622471g',
    'img_v3_0215h_648c717a-27d2-488e-af0b-3939d137f18g',
    'img_v3_0215h_e2505e86-d322-4079-a732-858425714b7g',
]

def main():
    print(f'准备重新处理复盘哥频道 20:01-20:02 时间段的 {len(IMAGE_KEYS)} 张图片')
    print('=' * 80)

    # 需要通过生产服务器的API或SSH连接来操作
    print('\n选项 1: 通过生产服务器API清除并重新处理')
    print('需要在生产服务器上执行以下命令:\n')

    for i, key in enumerate(IMAGE_KEYS, 1):
        print(f'# {i}. {key}')
        print(f'curl -X POST https://www.msgflow.vip/api/admin/ocr/reprocess \\')
        print(f'  -H "Authorization: Bearer YOUR_ADMIN_TOKEN" \\')
        print(f'  -H "Content-Type: application/json" \\')
        print(f'  -d \'{{"imageKey": "{key}"}}\'')
        print()

    print('\n' + '=' * 80)
    print('选项 2: 通过SSH在生产服务器上直接操作')
    print('=' * 80)
    print('\nSSH到服务器后执行:')
    print('cd /opt/msgflow/msgflowtrading')
    print()

    for i, key in enumerate(IMAGE_KEYS, 1):
        print(f'python3 ocr_admin_upload.py --clear-and-retry {key}')

    print('\n' + '=' * 80)
    print('选项 3: 通过数据库直接清除ocrText，让OCR consumer自动重新处理')
    print('=' * 80)
    print('\nSQL (在生产PostgreSQL上执行):')
    print(f'''
UPDATE "Msg"
SET "ocrText" = NULL, "ocrStatus" = 'pending'
WHERE "channelUuid" = '{FUPAIGE_UUID}'
AND "createdAt" >= '2026-09-14T20:01:00.000Z'
AND "createdAt" <= '2026-09-14T20:03:00.000Z'
AND "imageKey" IS NOT NULL;
''')
    print('\n然后OCR consumer会自动从队列中重新处理这些图片。')

if __name__ == '__main__':
    main()
