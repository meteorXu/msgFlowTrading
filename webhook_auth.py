import hashlib
import hmac


def verify_signature(payload_body: bytes, signature: str, secret: str) -> bool:
    if not signature or not secret:
        return False
    expected = hmac.new(secret.encode(), payload_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={expected}", signature)


def verify_token(provided: str, expected: str) -> bool:
    return bool(provided and expected and hmac.compare_digest(provided, expected))
