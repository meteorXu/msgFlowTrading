#!/usr/bin/env python3
"""
清理李梦尘频道（cmqb1ecwz000l9wil0jkwgnr6）历史无效消息
过滤条件：包含 '@修仙之路' 的消息
"""

import sys
import json
from pathlib import Path

# 加载数据库配置
env_file = Path(__file__).parent / ".env.production"
if not env_file.exists():
    print("ERROR: .env.production not found")
    sys.exit(1)

# 读取 DATABASE_URL
database_url = None
for line in env_file.read_text(encoding="utf-8").splitlines():
    if line.startswith("DATABASE_URL="):
        database_url = line.split("=", 1)[1].strip().strip('"')
        break

if not database_url:
    print("ERROR: DATABASE_URL not found in .env.production")
    sys.exit(1)

print(f"Connecting to database...")

# 连接数据库
try:
    import psycopg2
except ImportError:
    print("ERROR: psycopg2 not installed. Run: pip install psycopg2-binary")
    sys.exit(1)

conn = psycopg2.connect(database_url)
cursor = conn.cursor()

CHANNEL_ID = "cmqb1ecwz000l9wil0jkwgnr6"  # 李梦尘
FILTER_KEYWORD = "@修仙之路"

print(f"\n=== 清理李梦尘频道无效消息 ===")
print(f"Channel ID: {CHANNEL_ID}")
print(f"过滤关键词: {FILTER_KEYWORD}")
print("")

# 1. 查询匹配的消息数量
cursor.execute("""
    SELECT COUNT(*)
    FROM "Message"
    WHERE "channelId" = %s
      AND "content" LIKE %s
""", (CHANNEL_ID, f"%{FILTER_KEYWORD}%"))

count = cursor.fetchone()[0]
print(f"发现 {count} 条包含 '{FILTER_KEYWORD}' 的消息")

if count == 0:
    print("没有需要清理的消息")
    conn.close()
    sys.exit(0)

# 2. 显示示例消息
print("\n前5条示例消息：")
cursor.execute("""
    SELECT id, "createdAt", LEFT(content, 100) as preview
    FROM "Message"
    WHERE "channelId" = %s
      AND "content" LIKE %s
    ORDER BY "createdAt" DESC
    LIMIT 5
""", (CHANNEL_ID, f"%{FILTER_KEYWORD}%"))

for row in cursor.fetchall():
    msg_id, created_at, preview = row
    print(f"  - {created_at.strftime('%Y-%m-%d %H:%M:%S')}: {preview}...")

# 3. 确认删除
print(f"\n⚠️  即将删除 {count} 条消息，是否继续？")
confirm = input("输入 'yes' 确认删除: ").strip().lower()

if confirm != "yes":
    print("已取消")
    conn.close()
    sys.exit(0)

# 4. 执行删除
print("\n开始删除...")

# 先删除关联的 Image 记录
cursor.execute("""
    DELETE FROM "Image"
    WHERE "messageId" IN (
        SELECT id FROM "Message"
        WHERE "channelId" = %s
          AND "content" LIKE %s
    )
""", (CHANNEL_ID, f"%{FILTER_KEYWORD}%"))
deleted_images = cursor.rowcount
print(f"  删除了 {deleted_images} 条关联图片记录")

# 再删除 Message 记录
cursor.execute("""
    DELETE FROM "Message"
    WHERE "channelId" = %s
      AND "content" LIKE %s
""", (CHANNEL_ID, f"%{FILTER_KEYWORD}%"))
deleted_messages = cursor.rowcount

conn.commit()
print(f"  删除了 {deleted_messages} 条消息记录")
print("\n✅ 清理完成！")

conn.close()
