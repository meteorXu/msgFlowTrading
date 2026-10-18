#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import psycopg2

conn = psycopg2.connect(
    host='localhost',
    port=5432,
    user='msgflow',
    password='msgflow_password_2024',
    database='msgflow'
)
cur = conn.cursor()

# 查看所有频道
cur.execute('SELECT id, name, weight FROM "Channel" WHERE "isActive" = true ORDER BY weight DESC LIMIT 10')
print('=== 活跃频道 ===')
for row in cur.fetchall():
    print(f'ID: {row[0]}, Name: {row[1]}, Weight: {row[2]}')

# 更新投资风格
updates = [
    ('复盘哥', '短线'),
    ('私募机构圈', '中长线'),
    ('大成路', '盘面分析'),
]

print('')
print('=== 更新投资风格 ===')
for pattern, style in updates:
    cur.execute('UPDATE "Channel" SET "investmentStyle" = %s WHERE name LIKE %s AND "isActive" = true', (style, f'%{pattern}%'))
    print(f'{pattern} -> {style}: {cur.rowcount} rows updated')

conn.commit()

# 验证
cur.execute('SELECT name, "investmentStyle", weight FROM "Channel" WHERE "investmentStyle" IS NOT NULL ORDER BY weight DESC')
print('')
print('=== 已设置投资风格的频道 ===')
for row in cur.fetchall():
    print(f'{row[0]} | {row[1]} | 权重: {row[2]}')

cur.close()
conn.close()
