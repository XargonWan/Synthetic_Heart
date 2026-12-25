"""Workbench v1. Stdlib only. Copy alongside each adapter at packaging time."""
import http.client
import json
import re

PORT = 41837
LIMIT = 32768
FIELDS = {'project': 60, 'goal': 200, 'change': 300, 'question': 200}
DENY = re.compile(r'(?i)(?:[<>`{}\x00-\x1f\x7f]|https?://|[a-z]:[\\/]|\\\\|(?:^|\s)/\S+|\S+@\S+|\b(?:password|bearer|secret|api[_ -]?key|token)\s*[:= ]|\b(?:sk-|ghp_|github_pat_)|[\w-]{40,}|\[SYSTEM|ignore (?:all |the )?(?:prior|previous) instructions)')


def clean(value, size, optional=False):
    if type(value) is not str or len(value) > size or DENY.search(value) or not all(c.isprintable() for c in value):
        raise ValueError('unsafe text')
    if not optional and not value.strip():
        raise ValueError('missing text')
    return value.strip()


def validate(path, data):
    """Return a new strict request body. Refuse rather than truncate."""
    if type(data) is not dict:
        raise ValueError('object required')
    result = {}
    if path in ('publish', 'inbox', 'ack', 'revoke'):
        for k in (['route', 'event'] if path == 'publish' else ['route', 'note_id'] if path == 'ack' else ['route']):
            v = data.get(k)
            if not isinstance(v, str) or not re.fullmatch('[a-zA-Z0-9_-]{16,96}', v):
                raise ValueError('invalid identifier')
            result[k] = v
    if path == 'publish':
        for k, size in FIELDS.items():
            result[k] = clean(data.get(k), size, k == 'question')
        if data.get('state') not in ('active', 'blocked', 'completed'):
            raise ValueError('invalid state')
        result['state'] = data['state']
    elif path == 'feedback':
        wid, rev = data.get('work_id'), data.get('revision')
        if not isinstance(wid, str) or not re.fullmatch('[a-zA-Z0-9_-]{16,96}', wid) or type(rev) is not int or rev < 1:
            raise ValueError('invalid reference')
        result.update(work_id=wid, revision=rev, observation=clean(data.get('observation'), 240), suggested_check=clean(data.get('suggested_check'), 200, True))
    elif path not in ('snapshot', 'inbox', 'ack', 'revoke'):
        raise ValueError('unknown operation')
    if data.keys() != result.keys():
        raise ValueError('unexpected fields')
    return result


def request(path, data, token, port=PORT, timeout=0.4):
    """Never follow redirects, proxy or log. Return None if unavailable."""
    if not isinstance(token, str) or not re.fullmatch('[a-zA-Z0-9_-]{32,128}', token):
        return None
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        body = json.dumps(validate(path, data)).encode()
        conn.request('POST', '/v1/' + path, body, {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
        res = conn.getresponse()
        if res.status != 200:
            return None
        raw = res.read(LIMIT + 1)
        if len(raw) > LIMIT:
            return None
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) and obj.get('ok') is True else None
    except (ValueError, OSError, http.client.HTTPException, RecursionError):
        return None
    finally:
        conn.close()
