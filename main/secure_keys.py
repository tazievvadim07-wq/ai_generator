import os

from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv


class KeyEncryptionError(Exception):
    """Raised when the server cannot securely encrypt or decrypt an API key."""


def get_fernet():
    load_dotenv()
    key = os.getenv("API_KEY_ENCRYPTION_KEY", "").strip()
    if not key:
        raise KeyEncryptionError(
            "Не настроен ключ шифрования API-ключей. Добавьте API_KEY_ENCRYPTION_KEY в .env."
        )
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise KeyEncryptionError("Ключ шифрования API-ключей в .env имеет неверный формат.") from exc


def encrypt_api_key(api_key):
    try:
        return get_fernet().encrypt(api_key.encode("utf-8")).decode("ascii")
    except KeyEncryptionError:
        raise
    except Exception as exc:
        raise KeyEncryptionError("Не удалось зашифровать API-ключ.") from exc


def decrypt_api_key(encrypted_api_key):
    try:
        return get_fernet().decrypt(encrypted_api_key.encode("ascii")).decode("utf-8")
    except KeyEncryptionError:
        raise
    except (InvalidToken, UnicodeEncodeError, UnicodeDecodeError) as exc:
        raise KeyEncryptionError(
            "Не удалось расшифровать API-ключ. Проверьте API_KEY_ENCRYPTION_KEY в .env."
        ) from exc
