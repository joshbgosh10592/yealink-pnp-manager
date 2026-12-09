#!/usr/bin/env python3
"""Publication hygiene check; not a comprehensive secret scanner."""
import ipaddress
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
EXCLUDED = {'.git', '.venv', '__pycache__'}
DOC_NETS = [ipaddress.ip_network(x) for x in ('192.0.2.0/24', '198.51.100.0/24', '203.0.113.0/24')]


def findings(root):
    problems = []
    for p in sorted(root.rglob('*')):
        rel = p.relative_to(root)
        if any(part in EXCLUDED for part in rel.parts) or not p.is_file():
            continue
        if (p.is_symlink() or p.name in ('auth.json', 'site.json', 'installation.json', 'compose.json', 'portainer-stack.json')
                or p.name.startswith('.env') and p.name != '.env.example'
                or any(x in rel.parts for x in ('data', 'secrets', 'backups', 'local'))
                or p.suffix in ('.cfg', '.db', '.sqlite3', '.pem', '.key', '.log', '.zip')
                or '.sqlite3-' in p.name):
            problems.append((str(rel), 'runtime/private artifact'))
            continue
        try:
            text = p.read_text()
        except UnicodeError:
            problems.append((str(rel), 'unexpected binary file'))
            continue
        if re.search(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\bghp_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}', text):
            problems.append((str(rel), 'possible secret'))
        for value in set(re.findall(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])', text)):
            try:
                ip = ipaddress.ip_address(value)
            except ValueError:
                continue
            if (ip.is_private and not ip.is_loopback and not ip.is_unspecified
                    and not any(ip in n for n in DOC_NETS)):
                problems.append((str(rel), 'non-example private IP address'))
    return problems


def main():
    problems = findings(ROOT)
    if problems:
        # Do not print matched secret/IP text.
        for path, reason in problems:
            print(path + ': ' + reason)
        return 1
    print('Publication hygiene check passed: no detected runtime files, private IP literals or recognized secret tokens.')
    print('Also review staged files and enable GitHub secret scanning. This check is not a guarantee.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
