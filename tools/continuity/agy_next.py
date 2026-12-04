#!/usr/bin/env python3
"""Antigravity ConversationService helper for fresh-session handoffs."""
import sys
if sys.version_info < (3, 11):                                   # the system python3 of macOS can be older
    sys.exit('The mad- commands need Python 3.11 or newer; this is Python %d.%d. '
             'Install a newer one (on macOS: brew install python) and run the command with it.' % sys.version_info[:2])
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

import next_session
import session


def call_service(method, payload, timeout=15):
    addr = os.environ.get('ANTIGRAVITY_LS_ADDRESS', '').strip()
    token = os.environ.get('ANTIGRAVITY_CSRF_TOKEN', '').strip()
    if not addr or not token:
        raise ValueError('ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN is unset; ConversationService unavailable')
    url = f'http://{addr}/product.v1.ConversationService/{method}'
    body = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        url,
        data=body,
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'Connect-Protocol-Version': '1',
            'x-antigravity-csrf-token': token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        detail = e.read().decode('utf-8', 'replace')
        raise RuntimeError(f'{method} HTTP {e.code}: {detail}') from e
    except urllib.error.URLError as e:
        raise RuntimeError(f'{method} connection failed (if sandboxed, run with BypassSandbox: true): {e.reason}') from e


def create_successor(rid, model_override=None):
    req = session.read(next_session.request_path(rid))
    if not req:
        raise ValueError(f'Unknown handoff request {rid}')
    if req.get('status') == 'prepared':
        req = next_session.begin(rid)
    elif req.get('status') in ('created', 'activated') and req.get('child'):
        return next_session.output(req)
    elif req.get('status') != 'creating':
        raise ValueError(f'Request {rid} is {req.get("status")}; inspect receipt before creating')
    title = next_session.chat_title(req)
    prompt = next_session.successor_prompt(req)
    settings = req.get('settings') or {}
    model = model_override or settings.get('model') or 'pro'
    project_id = settings.get('project_id') or os.environ.get('ANTIGRAVITY_PROJECT_ID', '')
    payload = {
        'title': title,
        'model': model,
        'tags': ['mad', 'mad-next'],
        'prompt': [{'text': prompt}],
    }
    if project_id:
        payload['projectId'] = project_id
    res = call_service('CreateConversation', payload, timeout=30)
    conv = res.get('conversation') or {}
    child_id = conv.get('id')
    if not child_id:
        raise RuntimeError(f'CreateConversation returned no conversation.id: {res}')
    confirmed = next_session.confirm(rid, child_id, 'antigravity-ls')
    return next_session.output(confirmed)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    c = sub.add_parser('create')
    c.add_argument('request')
    c.add_argument('--model')
    s = sub.add_parser('status')
    s.add_argument('conversation_id')
    l = sub.add_parser('list')
    l.add_argument('--page-size', type=int, default=10)
    a = p.parse_args()
    if a.command == 'create':
        print(json.dumps(create_successor(a.request, a.model), indent=2))
    elif a.command == 'status':
        print(json.dumps(call_service('GetConversation', {'conversationId': a.conversation_id}), indent=2))
    else:
        print(json.dumps(call_service('ListConversations', {'pageSize': a.page_size}), indent=2))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, RuntimeError, OSError) as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)
