#!/usr/bin/env python3
"""
Fix message content parsing for <card> format messages.
"""
import re

def extract_card_content(content_str):
    """
    Extract text from <card>...</card> format.
    Used when msg_type is 'interactive' and content contains card markup.
    """
    if not content_str or not isinstance(content_str, str):
        return content_str

    # Remove <card> tags
    content = re.sub(r'</?card>', '', content_str)

    # Clean up the content
    content = content.strip()

    return content

def parse_message_body_content(body_content, msg_type=""):
    """
    Parse message body content based on msg_type.

    Args:
        body_content: The raw content from API
        msg_type: Message type (text, post, interactive, etc.)

    Returns:
        Parsed content string
    """
    if not body_content:
        return ""

    # If it's interactive type with <card> format
    if msg_type == "interactive" and isinstance(body_content, str) and '<card>' in body_content:
        return extract_card_content(body_content)

    # For other types, keep existing logic
    return body_content


if __name__ == "__main__":
    # Test with actual message
    test_content = """<card>
2026-10-19 13:27:40
▼ 一手订阅微信prp7878
    【中泰电新】#风电调研更新20261019
    #从整体风电需求来看，今年需求相比年初有所下调...
▲
</card>"""

    result = extract_card_content(test_content)
    print("Original length:", len(test_content))
    print("Parsed length:", len(result))
    print("\nParsed content:")
    print(result[:200])
