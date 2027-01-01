#!/usr/bin/env python3
"""Upload a local state file to the relay repo with GitHub Contents API (retry-safe for concurrent shards)."""
import base64, json, os, sys, time, urllib.error, urllib.request

REPO = os.environ.get('GH_REPO', 'ByunGwango/notes-cache')
BRANCH = os.environ.get('GH_BRANCH', 'main')
TOKEN = os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN')
if not TOKEN:
    raise SystemExit('GITHUB_TOKEN missing')


def api(method, url, data=None):
    body = json.dumps(data).encode('utf-8') if data is not None else None
    req = urllib.request.Request(url, data=body, method=method, headers={
        'Authorization': 'Bearer ' + TOKEN,
        'Accept': 'application/vnd.github+json',
        'Content-Type': 'application/json',
        'User-Agent': 'vomebook-relay-state',
    })
    with urllib.request.urlopen(req, timeout=90) as r:
        raw = r.read()
    return json.loads(raw.decode('utf-8')) if raw else {}


def main():
    if len(sys.argv) < 2:
        raise SystemExit('usage: gh_put_state.py <state_path> [commit_message]')
    path = sys.argv[1]
    msg = sys.argv[2] if len(sys.argv) > 2 else 'update ' + path
    if not os.path.exists(path):
        print('GH_PUT missing', path, flush=True)
        return
    local = open(path, 'rb').read()
    url = 'https://api.github.com/repos/%s/contents/%s' % (REPO, path)
    for attempt in range(10):
        sha = None
        try:
            meta = api('GET', url + '?ref=' + BRANCH)
            sha = meta.get('sha')
            content = meta.get('content')
            if content and meta.get('encoding') == 'base64':
                try:
                    if base64.b64decode(content) == local:
                        print('GH_PUT unchanged', path, flush=True)
                        return
                except Exception:
                    pass
            if not content and meta.get('size') == len(local) and meta.get('size', 0) <= 1024 * 1024:
                # Contents API omits content for >1MB; for small files should not happen
                pass
        except urllib.error.HTTPError as e:
            if e.code != 404:
                print('GH_PUT get err', e.code, e.read()[:160], flush=True)
                if e.code in (403, 429):
                    time.sleep(5 * (attempt + 1)); continue
                time.sleep(2)
                continue
        except Exception as e:
            print('GH_PUT get exc', repr(e)[:160], flush=True)
            time.sleep(2 + attempt)
            continue
        payload = {'message': msg, 'content': base64.b64encode(local).decode('ascii'), 'branch': BRANCH}
        if sha:
            payload['sha'] = sha
        try:
            res = api('PUT', url, payload)
            commit = (res.get('commit') or {}).get('sha', '')
            print('GH_PUT ok', path, 'size', len(local), 'commit', commit[:12], flush=True)
            return
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode('utf-8', 'ignore')
            print('GH_PUT put err', e.code, body, 'attempt', attempt, flush=True)
            if e.code in (409, 422, 429, 403):
                time.sleep(3 + attempt * 4 + (attempt % 3))
                continue
            time.sleep(2)
        except Exception as e:
            print('GH_PUT put exc', repr(e)[:160], 'attempt', attempt, flush=True)
            time.sleep(2 + attempt * 2)
    print('GH_PUT FAILED', path, flush=True)
    raise SystemExit(2)


if __name__ == '__main__':
    main()
