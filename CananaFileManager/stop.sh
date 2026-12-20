#!/bin/sh
# 停止 CananaFileManager（优先用 pid 文件，兜底按名字匹配）
APP=$(cd "$(dirname "$0")" && pwd)
STATE=${CFM_DIR:-$APP}
export CFM_DIR="$STATE"
HTTP_PORT=${CFM_HTTP_PORT:-8081}
HTTPS_PORT=${CFM_HTTPS_PORT:-8444}
export CFM_HTTP_PORT="$HTTP_PORT" CFM_HTTPS_PORT="$HTTPS_PORT"
PIDF=$STATE/CananaFileManager.pid
killed=0
if [ -f "$PIDF" ]; then
    P=$(cat "$PIDF" 2>/dev/null)
    if [ -n "$P" ] && kill -0 "$P" 2>/dev/null; then
        kill "$P" 2>/dev/null && killed=1
    fi
    rm -f "$PIDF"
fi
[ "$killed" = 0 ] && pkill -f "$APP/CananaFileManager.py" 2>/dev/null && killed=1
# 等端口真正释放（最多 3 秒），否则紧接着 start 会误判「已在运行」
i=0
while [ $i -lt 30 ] && netstat -lnt 2>/dev/null | grep -Eq ":($HTTP_PORT|$HTTPS_PORT) "; do
    sleep 0.1
    i=$((i+1))
done

if [ "$killed" = 1 ]; then
    echo "CananaFileManager 已停止"
else
    echo "本来就没运行"
fi
