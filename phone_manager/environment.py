"""Compose-native settings with backwards-compatible file configuration."""
import json
import os
from pathlib import Path
import secrets
from werkzeug.security import check_password_hash, generate_password_hash


def json_setting(name):
    try:
        return json.loads(os.environ[name])
    except (ValueError, TypeError):
        raise ValueError(name + ' must contain valid JSON; value suppressed') from None


def credentials(manager):
    if 'ADMIN_PASSWORD' not in os.environ:
        return json.loads(Path(os.environ.get('AUTH_FILE', '/secrets/auth.json')).read_text())
    password = os.environ['ADMIN_PASSWORD']
    username = os.environ.get('ADMIN_USERNAME', 'admin')
    if not 8 <= len(password) <= 256 or password == 'CHANGE-ME-BEFORE-DEPLOYING':
        raise ValueError('Set ADMIN_PASSWORD to your own password of 8–256 characters')
    if not username or len(username) > 128 or not username.isascii() or any(ord(c) <= 32 for c in username):
        raise ValueError('ADMIN_USERNAME must be 1–128 printable ASCII characters without spaces')
    path = manager.data / 'web-auth.json'
    with manager.lock():
        auth = json.loads(path.read_text()) if path.exists() else None
        if (auth and auth.get('username') == username and
                check_password_hash(auth.get('password_hash', ''), password)):
            return auth
        auth = {'username':username,
                'password_hash':generate_password_hash(password, method='pbkdf2:sha256:1000000'),
                'session_key':secrets.token_hex(48)}
        temporary = path.with_name('.web-auth-' + secrets.token_hex(12))
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as f:
                json.dump(auth, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()
        return auth
