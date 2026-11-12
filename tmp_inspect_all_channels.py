import base64
import getpass
import json
import shlex

import paramiko


SQL = r"""
WITH ms AS (
  SELECT "channelId",
         COUNT(*)::int AS messages,
         COUNT(*) FILTER (WHERE btrim(content) = '')::int AS empty,
         COUNT(*) FILTER (WHERE btrim(content) = '请升级至最新版本客户端，以查看内容')::int AS placeholder_exact,
         COUNT(*) FILTER (WHERE content LIKE '%请升级至最新版本客户端，以查看内容%')::int AS placeholder_contains
  FROM "Message"
  GROUP BY "channelId"
), ims AS (
  SELECT m."channelId",
         COUNT(mi.id)::int AS image_rows,
         COUNT(mi.id) FILTER (WHERE mi."ocrStatus" = 'pending')::int AS image_pending,
         COUNT(mi.id) FILTER (WHERE mi."ocrStatus" = 'failed')::int AS image_failed,
         COUNT(mi.id) FILTER (WHERE mi."ocrStatus" = 'success')::int AS image_success
  FROM "Message" m
  JOIN "MessageImage" mi ON mi."messageId" = m.id
  GROUP BY m."channelId"
)
SELECT c.id, c.name, c."isActive", c."ocrEnabled", c."feishuChatIds", c."initTime",
       COALESCE(ms.messages, 0) AS messages,
       COALESCE(ms.empty, 0) AS empty,
       COALESCE(ms.placeholder_exact, 0) AS placeholder_exact,
       COALESCE(ms.placeholder_contains, 0) AS placeholder_contains,
       COALESCE(ims.image_rows, 0) AS image_rows,
       COALESCE(ims.image_pending, 0) AS image_pending,
       COALESCE(ims.image_failed, 0) AS image_failed,
       COALESCE(ims.image_success, 0) AS image_success
FROM "Channel" c
LEFT JOIN ms ON ms."channelId" = c.id
LEFT JOIN ims ON ims."channelId" = c.id
ORDER BY c.name
"""

INVALID_DETAIL_SQL = r"""
WITH invalid AS (
  SELECT m.id, m."channelId", m."feishuMsgId", m."createdAt", m.content,
         (btrim(m.content) = '') AS is_empty,
         (btrim(m.content) = '请升级至最新版本客户端，以查看内容') AS is_placeholder
  FROM "Message" m
  WHERE btrim(m.content) = ''
     OR btrim(m.content) = '请升级至最新版本客户端，以查看内容'
), per_message AS (
  SELECT i.*,
         COUNT(mi.id)::int AS image_count,
         COUNT(mi.id) FILTER (WHERE mi."ocrStatus" = 'pending')::int AS pending_images,
         COUNT(mi.id) FILTER (WHERE mi."ocrStatus" = 'failed')::int AS failed_images,
         COUNT(mi.id) FILTER (WHERE mi."ocrStatus" = 'success')::int AS success_images,
         COUNT(mi.id) FILTER (WHERE mi."ocrStatus" = 'success' AND COALESCE(mi."ocrText", '') <> '')::int AS success_with_text,
         MIN(mi."createdAt") AS first_image_at
  FROM invalid i
  LEFT JOIN "MessageImage" mi ON mi."messageId" = i.id
  GROUP BY i.id, i."channelId", i."feishuMsgId", i."createdAt", i.content, i.is_empty, i.is_placeholder
)
SELECT c.id, c.name,
       COUNT(*) FILTER (WHERE p.is_empty)::int AS empty_messages,
       COUNT(*) FILTER (WHERE p.is_placeholder)::int AS placeholder_messages,
       COUNT(*) FILTER (WHERE p.image_count = 0)::int AS no_image_messages,
       COUNT(*) FILTER (WHERE p.image_count > 0)::int AS with_image_messages,
       COUNT(*) FILTER (WHERE p.pending_images > 0)::int AS with_pending_image_messages,
       COUNT(*) FILTER (WHERE p.failed_images > 0)::int AS with_failed_image_messages,
       COUNT(*) FILTER (WHERE p.success_with_text > 0)::int AS success_ocr_but_invalid_content,
       SUM(p.image_count)::int AS image_count,
       SUM(p.pending_images)::int AS pending_images,
       SUM(p.failed_images)::int AS failed_images,
       SUM(p.success_images)::int AS success_images,
       MIN(p."createdAt") AS oldest_invalid_message,
       MAX(p."createdAt") AS newest_invalid_message
FROM per_message p
JOIN "Channel" c ON c.id = p."channelId"
GROUP BY c.id, c.name
ORDER BY c.name
"""


def main():
    js = (
        'const {PrismaClient}=require("@prisma/client");'
        'const p=new PrismaClient();'
        f'const sql={json.dumps(SQL, ensure_ascii=False)};'
        f'const detailSql={json.dumps(INVALID_DETAIL_SQL, ensure_ascii=False)};'
        'Promise.all([p.$queryRawUnsafe(sql),p.$queryRawUnsafe(detailSql)])'
        '.then(([rows,details])=>console.log(JSON.stringify({rows,details})))'
        '.catch(e=>{console.error(e.stack);process.exitCode=1})'
        '.finally(()=>p.$disconnect());'
    )
    encoded = base64.b64encode(js.encode("utf-8")).decode("ascii")
    remote_cmd = "docker exec msgflow-web node -e " + shlex.quote(
        f'eval(Buffer.from("{encoded}","base64").toString())'
    )

    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.connect(
        "43.133.197.160",
        username="root",
        password=getpass.getpass("SSH password: "),
        timeout=20,
    )
    _, stdout, stderr = client.exec_command(remote_cmd, timeout=90)
    db_result = json.loads(stdout.read().decode("utf-8"))
    db_rows = db_result["rows"]
    invalid_details = db_result["details"]
    error = stderr.read().decode("utf-8", errors="replace")
    if error:
        raise RuntimeError(error)

    config_program = (
        "import json; d=json.load(open('/app/msgflowtrading/sync_config.json')); "
        "print(json.dumps([{k:t.get(k) for k in ('channelUuid','group_name','init_time','chat_ids','enable','ocr_enabled')} "
        "for t in d.get('tasks',[])],ensure_ascii=False))"
    )
    _, stdout, stderr = client.exec_command(
        "python3 -c " + shlex.quote(config_program), timeout=30
    )
    config_rows = json.loads(stdout.read().decode("utf-8"))
    error = stderr.read().decode("utf-8", errors="replace")
    if error:
        raise RuntimeError(error)
    client.close()

    def chat_ids(raw):
        try:
            decoded = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            decoded = raw
        if isinstance(decoded, str):
            return [decoded] if decoded else []
        if isinstance(decoded, list):
            return [
                item.get("chat_id") if isinstance(item, dict) else item
                for item in decoded
                if (item.get("chat_id") if isinstance(item, dict) else item)
            ]
        return []

    tasks_by_channel = {t.get("channelUuid"): t for t in config_rows if t.get("channelUuid")}
    active_rows = [row for row in db_rows if row["isActive"]]
    zero_message_rows = [row for row in active_rows if row["messages"] == 0]
    dirty_rows = [row for row in db_rows if row["empty"] or row["placeholder_exact"] or row["placeholder_contains"]]
    missing_tasks = [
        {"id": row["id"], "name": row["name"], "initTime": row["initTime"], "messages": row["messages"]}
        for row in active_rows if row["id"] not in tasks_by_channel
    ]
    chat_mismatches = []
    init_mismatches = []
    for row in active_rows:
        task = tasks_by_channel.get(row["id"])
        if not task:
            continue
        db_ids = chat_ids(row["feishuChatIds"])
        task_ids = chat_ids(task.get("chat_ids"))
        if sorted(db_ids) != sorted(task_ids):
            chat_mismatches.append({"id": row["id"], "name": row["name"], "db": db_ids, "trading": task_ids})
        if row["initTime"] != task.get("init_time"):
            init_mismatches.append({"id": row["id"], "name": row["name"], "db": row["initTime"], "trading": task.get("init_time")})

    result = {
        "web_database_channel_count": len(db_rows),
        "active_channels": len(active_rows),
        "trading_task_count": len(config_rows),
        "active_zero_message_channels": zero_message_rows,
        "active_channels_missing_from_trading_config": missing_tasks,
        "chat_id_mismatches": chat_mismatches,
        "init_time_mismatch_count": len(init_mismatches),
        "init_time_mismatch_examples": init_mismatches[:20],
        "invalid_content_channel_count": len(dirty_rows),
        "invalid_content_rows_by_channel": [
            {"id": r["id"], "name": r["name"], "empty": r["empty"],
             "placeholder_exact": r["placeholder_exact"], "placeholder_contains": r["placeholder_contains"]}
            for r in dirty_rows
        ],
        "invalid_message_ocr_breakdown_by_channel": invalid_details,
        "totals": {
            "messages": sum(r["messages"] for r in db_rows),
            "empty_messages": sum(r["empty"] for r in db_rows),
            "placeholder_exact_messages": sum(r["placeholder_exact"] for r in db_rows),
            "placeholder_contains_messages": sum(r["placeholder_contains"] for r in db_rows),
            "image_rows": sum(r["image_rows"] for r in db_rows),
            "image_pending": sum(r["image_pending"] for r in db_rows),
            "image_failed": sum(r["image_failed"] for r in db_rows),
            "image_success": sum(r["image_success"] for r in db_rows),
        },
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
