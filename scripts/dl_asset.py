#!/usr/bin/env python3
"""分段下载 GitHub release 资产（绕过代理 4MB 掐断 / 续传错位）。

每段固定 1MB，用 Range 明确请求，校验 206 与字节数；任一异常重试该段。
用法: python dl_asset.py <asset_id> <repo> <out> [size]
token 从环境变量 GITHUB_TOKEN 取。
"""
import os, sys, time, json, urllib.request

def api(asset_id, repo, tok):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases/assets/{asset_id}",
        headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)

def resolve_url(asset_id, repo, tok):
    # 用 HEAD/小 Range 拿 302 Location
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases/assets/{asset_id}",
        headers={"Authorization": f"Bearer {tok}", "Accept": "application/octet-stream"})
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    op = urllib.request.build_opener(NoRedirect)
    try:
        op.open(req, timeout=30)
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            return e.headers["Location"]
        raise
    raise RuntimeError("no redirect")

def fetch_range(url, start, end):
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status, r.read()

def main():
    asset_id, repo, out = sys.argv[1], sys.argv[2], sys.argv[3]
    tok = os.environ["GITHUB_TOKEN"]
    meta = api(asset_id, repo, tok)
    size = int(sys.argv[4]) if len(sys.argv) > 4 else int(meta["size"])
    print(f"asset {meta['name']} size={size} updated={meta.get('updated_at')}", flush=True)
    CH = 1024 * 1024
    pos = os.path.getsize(out) if os.path.exists(out) else 0
    if pos > size:
        pos = 0
    with open(out, "r+b" if pos else "wb") as f:
        f.truncate(pos)
        f.seek(pos)
    while pos < size:
        end = min(pos + CH - 1, size - 1)
        ok = False
        for attempt in range(1, 8):
            try:
                url = resolve_url(asset_id, repo, tok)
                st, data = fetch_range(url, pos, end)
                if st == 206 and len(data) == end - pos + 1:
                    with open(out, "r+b") as f:
                        f.seek(pos); f.write(data); f.flush()
                    pos += len(data)
                    ok = True
                    print(f"{pos}/{size}", flush=True)
                    break
                print(f"  attempt {attempt}: status={st} len={len(data)} want={end-pos+1}", flush=True)
            except Exception as e:
                print(f"  attempt {attempt}: {type(e).__name__} {e}", flush=True)
            time.sleep(2)
        if not ok:
            print("FAILED", flush=True); return 1
    print("DONE", os.path.getsize(out), flush=True)
    return 0

if __name__ == "__main__":
    sys.exit(main())
