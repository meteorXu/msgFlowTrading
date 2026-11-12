import getpass
import json
import shlex

import paramiko


SQL = r'''
WITH counts AS (
  SELECT "channelId", COUNT(*)::int AS message_count, MAX("createdAt") AS latest_message_at
  FROM "Message" GROUP BY "channelId"
), candidates AS (
  SELECT c.id, c.name, c."investmentStyle" AS style, c.weight,
         COALESCE(mc.message_count, 0) AS message_count, mc.latest_message_at
  FROM "Channel" c LEFT JOIN counts mc ON mc."channelId" = c.id
  WHERE c."isActive" = true AND c."isListed" = true
), selected AS (
  SELECT c.*, json_agg(json_build_object(
    'createdAt', s."createdAt",
    'content', left(regexp_replace(COALESCE(s.content, ''), E'[\\n\\r\\t]+', ' ', 'g'), 300),
    'imageCount', (SELECT COUNT(*)::int FROM "MessageImage" si WHERE si."messageId" = s.id)
  ) ORDER BY s."createdAt" DESC) AS samples
  FROM candidates c
  JOIN LATERAL (
    SELECT m.id, m."createdAt", m.content FROM "Message" m
    WHERE m."channelId" = c.id ORDER BY m."createdAt" DESC LIMIT 5
  ) s ON true
  WHERE c.style IS NULL OR c.name IN (
    '洪灏', '震哥', '傅里叶的猫', '2030FY', '大V合集', '三线文案大锅饭',
    '壹霆', '悟道寻龙', '星星奶爸', '科学玩吧'
  )
  GROUP BY c.id, c.name, c.style, c.weight, c.message_count, c.latest_message_at
)
SELECT json_build_object(
  'channels', (SELECT COALESCE(json_agg(json_build_object(
      'id', id, 'name', name, 'style', style, 'weight', weight,
      'message_count', message_count, 'latest_message_at', latest_message_at
    ) ORDER BY weight DESC NULLS LAST, name), '[]'::json) FROM candidates),
  'samples', (SELECT COALESCE(json_agg(json_build_object('id', id, 'name', name, 'style', style,
      'message_count', message_count, 'latest_message_at', latest_message_at, 'samples', samples)
      ORDER BY weight DESC NULLS LAST, name), '[]'::json) FROM selected)
);
'''


def main():
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.connect(
        "43.133.197.160",
        username="root",
        password=getpass.getpass("SSH password: "),
        timeout=20,
    )
    cmd = "docker exec msgflow-postgres psql -U msgflow -d msgflow -t -A -c " + shlex.quote(SQL)
    _, stdout, stderr = client.exec_command(cmd, timeout=90)
    out = stdout.read().decode("utf-8", errors="replace").strip()
    err = stderr.read().decode("utf-8", errors="replace").strip()
    client.close()
    if err:
        raise RuntimeError(err)
    data = json.loads(out)
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
