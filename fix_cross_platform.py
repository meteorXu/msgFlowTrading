#!/usr/bin/env python3
"""批量修复所有使用 CREATE_NO_WINDOW 的文件，使其跨平台兼容"""
import re
from pathlib import Path

files_to_fix = [
    'msgflowtrading.py',
    'ocr_image_pipeline.py',
    'watermark_preview_batch.py',
]

for filename in files_to_fix:
    filepath = Path(filename)
    if not filepath.exists():
        print(f'跳过不存在的文件: {filename}')
        continue

    content = filepath.read_text(encoding='utf-8')

    # 检查是否已导入 sys
    if 'import sys' not in content:
        # 在其他 import 后添加
        content = re.sub(
            r'(import \w+\n)',
            r'\1import sys\n',
            content,
            count=1
        )

    # 添加平台检查
    if 'IS_WINDOWS' not in content:
        content = re.sub(
            r'(import .*\n)(.*\n)*?(^[^import#\n])',
            r'\1\nIS_WINDOWS = sys.platform == "win32"\n\n\3',
            content,
            count=1,
            flags=re.MULTILINE
        )

    # 替换所有 creationflags=subprocess.CREATE_NO_WINDOW
    content = re.sub(
        r'creationflags=subprocess\.CREATE_NO_WINDOW',
        r'creationflags=subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0',
        content
    )

    filepath.write_text(content, encoding='utf-8')
    print(f'✓ 修复: {filename}')

print('\n所有文件已修复')
