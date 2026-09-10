#!/usr/bin/env python3
"""OCR processing for admin-uploaded images to replace failed OCR attempts."""

import base64
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent))

from ocr_engine import ocr_image_b64
from image_meta import image_dims_from_bytes

# Database connection
try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:
    print(json.dumps({"success": False, "error": "psycopg2 not installed"}))
    sys.exit(1)


def get_db_connection():
    """Get database connection from environment."""
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise Exception("DATABASE_URL not set")
    return psycopg2.connect(database_url)


def process_uploaded_image(file_path: str, channel_id: str, channel_name: str, root_image_key: str, feishu_msg_id: str):
    """Process uploaded image with OCR and update existing MessageImage record."""
    try:
        # Read image file
        image_path = Path(file_path)
        if not image_path.exists():
            return {"success": False, "error": "Image file not found"}

        image_bytes = image_path.read_bytes()
        image_b64 = base64.b64encode(image_bytes).decode("utf-8")

        # Get image dimensions
        try:
            width, height = image_dims_from_bytes(image_bytes)
            dimensions = f"{width}x{height}"
        except Exception:
            dimensions = "unknown"

        conn = get_db_connection()
        cur = conn.cursor(cursor_factory=RealDictCursor)

        try:
            # Find existing MessageImage record by rootImageKey
            cur.execute(
                """
                SELECT id, "imageKey", "messageId", "ocrStatus"
                FROM "MessageImage"
                WHERE "imageKey" = %s
                LIMIT 1
                """,
                (root_image_key,),
            )
            existing_image = cur.fetchone()

            # Run OCR
            print(f"[OCR] Processing uploaded image for: {root_image_key}", file=sys.stderr)
            ocr_result = ocr_image_b64(
                image_b64,
                image_key=root_image_key,
                context={
                    "channel_name": channel_name,
                    "channel_uuid": channel_id,
                    "message_id": feishu_msg_id,
                    "attempts": 1,
                }
            )

            ocr_text = ocr_result.get("text", "").strip()
            ocr_status = "success" if ocr_text else "failed"

            if existing_image:
                # Update existing MessageImage record
                cur.execute(
                    """
                    UPDATE "MessageImage"
                    SET "ocrText" = %s, "ocrStatus" = %s
                    WHERE id = %s
                    """,
                    (ocr_text or None, ocr_status, existing_image["id"]),
                )
                print(f"[OCR] Updated existing MessageImage: {root_image_key} status={ocr_status} len={len(ocr_text)}", file=sys.stderr)
            else:
                # No existing record found - check if we need to create Message first
                cur.execute(
                    """
                    SELECT id FROM "Message"
                    WHERE "feishuMsgId" = %s
                    LIMIT 1
                    """,
                    (feishu_msg_id,),
                )
                message_row = cur.fetchone()

                if not message_row:
                    # Create a new message record
                    now = datetime.now(timezone.utc)
                    cur.execute(
                        """
                        INSERT INTO "Message" (id, "channelId", "feishuMsgId", content, "createdAt")
                        VALUES (gen_random_uuid(), %s, %s, %s, %s)
                        RETURNING id
                        """,
                        (channel_id, feishu_msg_id, f"[管理员上传图片] {dimensions}", now),
                    )
                    message_row = cur.fetchone()

                message_id = message_row["id"]

                # Create new MessageImage record
                now = datetime.now(timezone.utc)
                cur.execute(
                    """
                    INSERT INTO "MessageImage" (id, "messageId", "imageKey", "ocrText", "ocrStatus", "createdAt")
                    VALUES (gen_random_uuid(), %s, %s, %s, %s, %s)
                    """,
                    (message_id, root_image_key, ocr_text or None, ocr_status, now),
                )
                print(f"[OCR] Created new MessageImage: {root_image_key} status={ocr_status} len={len(ocr_text)}", file=sys.stderr)

            conn.commit()

            return {
                "success": True,
                "imageKey": root_image_key,
                "ocrText": ocr_text,
                "ocrStatus": ocr_status,
            }

        except Exception as e:
            conn.rollback()
            print(f"[OCR] Database error: {e}", file=sys.stderr)
            return {"success": False, "error": f"Database error: {str(e)}"}

        finally:
            cur.close()
            conn.close()

    except Exception as e:
        print(f"[OCR] Processing error: {e}", file=sys.stderr)
        return {"success": False, "error": str(e)}


def main():
    if len(sys.argv) != 6:
        print(json.dumps({"success": False, "error": "Usage: ocr_admin_upload.py <file_path> <channel_id> <channel_name> <root_image_key> <feishu_msg_id>"}))
        sys.exit(1)

    file_path = sys.argv[1]
    channel_id = sys.argv[2]
    channel_name = sys.argv[3]
    root_image_key = sys.argv[4]
    feishu_msg_id = sys.argv[5]

    result = process_uploaded_image(file_path, channel_id, channel_name, root_image_key, feishu_msg_id)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
