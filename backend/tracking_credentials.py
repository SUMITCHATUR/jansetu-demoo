import hashlib
import hmac
import secrets


_MIN_CREDENTIAL_LENGTH = 40
_MAX_CREDENTIAL_LENGTH = 128


def generate_tracking_credential() -> str:
    return secrets.token_urlsafe(32)


def hash_tracking_credential(credential: str) -> str:
    return hashlib.sha256(credential.encode("utf-8")).hexdigest()


def verify_tracking_credential(
    stored_hash: str | None,
    credential: str | None,
) -> bool:
    if (
        stored_hash is None
        or credential is None
        or not _MIN_CREDENTIAL_LENGTH <= len(credential) <= _MAX_CREDENTIAL_LENGTH
    ):
        return False
    return hmac.compare_digest(stored_hash, hash_tracking_credential(credential))
