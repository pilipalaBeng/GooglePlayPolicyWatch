"""Trusted one-request boundary for the assistant; installation supplies paths and credentials."""
from __future__ import annotations

import json
from pathlib import Path
import sys

MAX_INPUT = 64 * 1024
FIELDS = {'to', 'subject', 'body'}


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate key')
    return result


def handle(wire, app):
    try:
        if len(wire) > MAX_INPUT:
            raise ValueError
        args = json.loads(wire.decode('utf-8'), object_pairs_hook=unique_object)
        if (type(args) is not dict or set(args) != FIELDS
                or any(not isinstance(v, str) or not v.strip() for v in args.values())
                or not args['subject'].isprintable()):
            raise ValueError
    except (ValueError, RecursionError):
        return {'status': 'not_sent', 'code': 'invalid_request'}
    try:
        cfg = json.loads((app.parent / 'settings.json').read_text(encoding='utf-8-sig'),
                         object_pairs_hook=unique_object)
        if not isinstance(cfg, dict):
            raise ValueError
    except (OSError, ValueError, RecursionError):
        return {'status': 'not_sent', 'code': 'invalid_config'}
    # -I keeps the caller's cwd and PYTHONPATH out of sys.path. Only add this deployment.
    sys.path.insert(0, str(app))
    try:
        from channels import send_email
    except (ImportError, OSError, ValueError):
        return {'status': 'not_sent', 'code': 'worker_unavailable'}
    try:
        return send_email(cfg, args['to'], args['subject'], args['body'])
    except Exception:
        # After entering the SMTP action, loss of the receipt cannot disprove acceptance.
        return {'status': 'unconfirmed', 'code': 'submission_unknown'}


if __name__ == '__main__':
    result = ({'status': 'not_sent', 'code': 'invalid_request'} if len(sys.argv) != 1
              else handle(sys.stdin.buffer.read(MAX_INPUT + 1), Path(__file__).resolve().parent))
    print(json.dumps(result, ensure_ascii=True, separators=(',', ':')))
