#!/usr/bin/env bash
# 从 GitHub release 取资产，带断点续传。
# 代理会在 4MB 附近掐断连接，一次 curl 拿不全；这里用 curl -C - 反复续传，
# 直到本地字节数与远端 size 完全一致（少一个字节都不算成功）。
#
# 用法: fetch_asset.sh <asset_id> <expect_size> <out_path>
set -u
TOK="${GITHUB_TOKEN:?需要 GITHUB_TOKEN}"
ID="$1"; SZ="$2"; OUT="$3"
URL="https://api.github.com/repos/Ralsei2011/listenner-k5/releases/assets/$ID"

for i in $(seq 1 40); do
  CUR=$(stat -c%s "$OUT" 2>/dev/null || echo 0)
  if [ "$CUR" = "$SZ" ]; then
    echo "OK 完整: $CUR / $SZ"
    exit 0
  fi
  if [ "$CUR" -gt "$SZ" ]; then
    echo "本地比远端还大（$CUR > $SZ），删掉重来"
    rm -f "$OUT"; CUR=0
  fi
  echo "[$i] 已有 $CUR / $SZ，续传..."
  curl -sL --max-time 120 -C - \
    -H "Authorization: Bearer $TOK" \
    -H "Accept: application/octet-stream" \
    -o "$OUT" "$URL"
done

CUR=$(stat -c%s "$OUT" 2>/dev/null || echo 0)
echo "!! 重试 40 次仍未取全: $CUR / $SZ"
exit 1
