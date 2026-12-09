"""Interactive credential generation; password is never printed or stored in plaintext."""
import getpass
import json
import os
from pathlib import Path
import secrets
import sys
from werkzeug.security import generate_password_hash


def prompt_password():
    while True:
        password = getpass.getpass('Choose an admin password (8–256 characters): ')
        if len(password) < 8:
            print('Please use at least 8 characters. A longer, unique passphrase is recommended. Try again.')
            continue
        if len(password) > 256:
            print('Please use no more than 256 characters. Try again.')
            continue
        if password != getpass.getpass('Repeat password: '):
            print('Passwords did not match. Please try again.')
            continue
        return password


def main():
    destination = Path(sys.argv[1] if len(sys.argv) > 1 else '/secrets/auth.json')
    password = prompt_password()
    auth = {'username': 'admin', 'password_hash': generate_password_hash(password, method='pbkdf2:sha256:1000000'),
            'session_key': secrets.token_hex(48)}
    # Exclusive create: do not accidentally overwrite a live credential file.
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(auth, f)
    print('Created credentials for admin. Keep this file private.')


if __name__ == '__main__':
    main()
