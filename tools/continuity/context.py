"""Context measurements and thresholds shared by Claude, Codex and Antigravity adapters."""
import json
import os
from pathlib import Path
import tomllib


def parse_agy_compact_override(raw, window=1000000):
    """Parse AGY_CLI_AUTO_COMPACT_OVERRIDE (int, K/M shorthand, or % of window)."""
    text = (raw or '').strip().lower()
    if not text:
        return None
    try:
        if text.endswith('%'):
            pct = float(text[:-1])
            if 0 < pct <= 100 and window:
                return max(32000, int(window * (pct / 100.0)))
            return None
        scale = 1000 if text.endswith('k') else 1000000 if text.endswith('m') else 1
        n = float(text[:-1] if scale != 1 else text) * scale
        if n > 0:
            return max(32000, int(n))
    except ValueError:
        return None
    return None


def tool_text_bytes(value):
    """Estimate text, not encoded media bytes that the runtime counts separately."""
    def scrub(item):
        if isinstance(item, dict):
            if item.get('type') in ('image', 'image_url', 'input_image', 'audio', 'input_audio'):
                return '<media>'
            return {key: scrub(part) for key, part in item.items()}
        if isinstance(item, list):
            return [scrub(part) for part in item]
        if isinstance(item, str):
            if item.startswith(('data:image/', 'data:audio/')):
                return '<media>'
            # Some MCP outputs wrap their content blocks in a JSON string.
            if item.lstrip().startswith(('{', '[')):
                try:
                    return json.dumps(scrub(json.loads(item)))
                except ValueError:
                    pass
        return item
    return len(json.dumps(scrub(value)).encode())


def configured_limit(engine, model, cwd, records):
    """Honor local explicit compact windows; absence keeps measured fallback.

    Read only configuration, never credentials. A smaller explicit bound wins
    conservatively across discovered layers; runtime-only overrides still need
    client telemetry and the PreCompact backstop.
    """
    values = []
    if engine == 'antigravity':
        policy_path = Path(records) / 'tools/continuity/policy.json'
        pol = {}
        if policy_path.is_file():
            try:
                pol = json.loads(policy_path.read_text())
            except (OSError, ValueError):
                pol = {}
        window = pol.get('antigravity_default_window') or 1000000
        override = parse_agy_compact_override(os.environ.get('AGY_CLI_AUTO_COMPACT_OVERRIDE', ''), window)
        if override:
            return override
        n = pol.get('antigravity_compact_limit') or pol.get('antigravity_default_compact_limit')
        if isinstance(n, int) and not isinstance(n, bool) and n > 0:
            return n
        return None
    if engine == 'codex':
        paths = [Path.home() / '.codex/config.toml', Path(records) / '.codex/config.toml', Path(cwd) / '.codex/config.toml']
        for p in paths:
            if p.is_file():
                n = tomllib.loads(p.read_text()).get('model_auto_compact_token_limit')
                if isinstance(n, int) and not isinstance(n, bool) and n > 0:
                    values.append(n)
    else:
        env = os.environ.get('CLAUDE_CODE_AUTO_COMPACT_WINDOW', '').lower()
        if env:
            try:
                scale = 1000 if env.endswith('k') else 1000000 if env.endswith('m') else 1
                n = float(env[:-1] if scale != 1 else env) * scale
                return max(100000, min(1000000, int(n)))
            except ValueError:
                pass
        paths = [Path.home() / '.claude/settings.json']
        for base in [Path(records).parent, Path(records), Path(cwd)]:
            paths.extend([base / '.claude/settings.json', base / '.claude/settings.local.json'])
        for p in paths:
            if p.is_file():
                d = json.loads(p.read_text())
                n = d.get('modelSettings', {}).get(model or '', {}).get('autoCompactWindow', d.get('autoCompactWindow'))
                if isinstance(n, int) and not isinstance(n, bool) and n > 0:
                    values.append(n)
    return min(values) if values else None


def measure(path, engine, previous=None):
    """Incremental transcript read; current request usage, never cumulative billing.

    Retain partial final lines for the next call and reset on truncation/replacement.
    Claude input includes all cache categories; Codex cached tokens are a subset.
    """
    p = Path(path)
    stat = p.stat()
    m = dict(previous or {})
    if m.get('inode') != stat.st_ino or stat.st_size < m.get('offset', 0):
        m = {'offset': 0, 'calls': 0, 'context': 0, 'first_context': None}
    m['inode'] = stat.st_ino
    with p.open('rb') as stream:
        stream.seek(m.get('offset', 0))
        while True:
            line = stream.readline()
            if not line or not line.endswith(b'\n'):
                break
            m['offset'] = stream.tell()
            try:
                d = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if engine == 'antigravity':
                kind = d.get('type')
                if kind == 'PLANNER_RESPONSE':
                    inp = d.get('input_tokens') or 0
                    out = d.get('output_tokens') or 0
                    if inp or out:
                        # Antigravity input_tokens already includes cache_read_tokens.
                        m['context'] = inp + out
                        m['model'] = d.get('model') or m.get('model')
                        m['pending_tokens'] = 0
                    calls = d.get('tool_calls') or []
                    if isinstance(calls, list):
                        m['calls'] = m.get('calls', 0) + len(calls)
                elif kind == 'GENERIC':
                    content = d.get('content')
                    if content:
                        m['pending_tokens'] = m.get('pending_tokens', 0) + (tool_text_bytes(content) + 2) // 3
            elif engine == 'codex':
                q = d.get('payload') or {}
                if d.get('type') == 'turn_context':
                    m['model'] = q.get('model', m.get('model'))
                if d.get('type') == 'event_msg' and q.get('type') == 'task_started':
                    # Capacity is available before the first sampled response too.
                    m['window'] = q.get('model_context_window') or m.get('window')
                if d.get('type') == 'event_msg' and q.get('type') == 'token_count':
                    info = q.get('info') or {}
                    u = info.get('last_token_usage') or {}
                    m['context'] = u.get('total_tokens') or u.get('input_tokens') or m.get('context', 0)
                    m['window'] = info.get('model_context_window') or m.get('window')
                    m['pending_tokens'] = 0
                if d.get('type') == 'response_item' and q.get('type') in ('function_call_output', 'custom_tool_call_output'):
                    # Tool results have not appeared in last_token_usage yet.
                    # This is conservative input growth, not billed token usage.
                    m['pending_tokens'] = m.get('pending_tokens', 0) + (tool_text_bytes(q) + 2) // 3
                if d.get('type') == 'response_item' and q.get('type') in ('function_call', 'custom_tool_call'):
                    m['calls'] = m.get('calls', 0) + 1
            else:
                q = d.get('message') or {}
                if d.get('type') == 'assistant':
                    u = q.get('usage') or {}
                    n = sum(u.get(k, 0) or 0 for k in ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens', 'output_tokens'))
                    if n:
                        m['context'] = n
                        m['model'] = q.get('model', m.get('model'))
                    for item in q.get('content', []):
                        if isinstance(item, dict) and item.get('type') == 'tool_use':
                            m['calls'] = m.get('calls', 0) + 1
            if m.get('context') and m.get('first_context') is None:
                m['first_context'] = m['context']
    return m


def thresholds(window, compact_at=None, growth=0, engine=None):
    """Leave room for one unexpectedly large response and a real handoff.

    window must be observed runtime capacity. 90% is a conservative fallback
    estimate, not a claim about the client's compaction implementation.
    """
    if engine == 'antigravity':
        effective = compact_at or window
        if not effective or effective < 32000:
            return None
        ceiling = min(window, compact_at) if (window and compact_at) else (compact_at or int(window * .85))
        reserve = max(16000, int(ceiling * .12), min(int(growth * 2), int(ceiling * .25)))
        reserve = min(reserve, max(1, ceiling // 2))
        drain = max(1, ceiling - reserve)
        warn = max(1, drain - min(max(12000, int(ceiling * .10)), max(1, drain // 2)))
        return {'ceiling': ceiling, 'warn': warn, 'drain': drain, 'reserve': reserve,
                'source': 'Antigravity compact threshold' if compact_at else '85% Antigravity window estimate'}
    if not window or window < 32000:
        return None
    ceiling = min(window, compact_at or int(window * .90))
    reserve = max(20000, int(window * .08), min(int(growth * 2), int(window * .20)))
    if engine == 'codex':
        # Leave a full checkpoint/receipt/create/confirm runway, including tool
        # results and changing next-turn instructions that telemetry omits.
        ceiling = min(ceiling, int(window * .80))
        reserve = max(32000, int(window * .12), min(int(growth * 2), int(window * .25)))
    reserve = min(reserve, max(1, ceiling // 2))
    drain = max(1, ceiling - reserve)
    warn = max(1, drain - min(max(16000, int(window * .08)), max(1, drain // 2)))
    return {'ceiling': ceiling, 'warn': warn, 'drain': drain, 'reserve': reserve,
            'source': 'configured compaction threshold' if compact_at else
                      ('80% Codex runtime-window ceiling' if engine == 'codex' else '90% runtime-window estimate')}


def phase(context, limits):
    if not limits:
        return 'unknown'
    if context >= limits['ceiling']:
        return 'emergency'
    if context >= limits['drain']:
        return 'handoff'
    if context >= limits['warn']:
        return 'checkpoint'
    return 'work'
