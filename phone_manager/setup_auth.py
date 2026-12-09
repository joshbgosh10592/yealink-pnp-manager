"""Interactive credential generation; password is never printed or stored in plaintext."""
import getpass
import json
import os
from pathlib import Path
import secrets
import sys
from werkzeug.security import generate_password_hash


def main():
    destination = Path(sys.argv[1] if len(sys.argv) > 1 else '/secrets/auth.json')
    password = getpass.getpass('New admin password (at least 16 characters): ')
    if len(password) < 16 or password != getpass.getpass('Repeat password: '):
        raise SystemExit('Passwords must match and contain at least 16 characters.')
    auth = {'username': 'admin', 'password_hash': generate_password_hash(password, method='pbkdf2:sha256:1000000'),
            'session_key': secrets.token_hex(48)}
    # Exclusive create: do not accidentally overwrite a live credential file.
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(auth, f)
    print('Created credentials for admin. Keep this file private.')


if __name__ == '__main__':
    main()
