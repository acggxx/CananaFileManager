#!/bin/sh
# CananaFileManager: 启动文件管理服务（守护进程，脱离启动器进程组）
# 脚本随包目录走；可变状态（证书/日志/pid）在 CFM_DIR（Store 包为 data/，其余默认包目录）
APP=$(cd "$(dirname "$0")" && pwd)
STATE=${CFM_DIR:-$APP}
export CFM_DIR="$STATE"
LOG=$STATE/CananaFileManager.log
HTTP_PORT=${CFM_HTTP_PORT:-8081}
HTTPS_PORT=${CFM_HTTPS_PORT:-8444}
export CFM_HTTP_PORT="$HTTP_PORT" CFM_HTTPS_PORT="$HTTPS_PORT"
running() { netstat -lnt 2>/dev/null | grep -Eq ":($HTTP_PORT|$HTTPS_PORT) "; }

if running; then
    echo "CananaFileManager 已在运行"
    exit 0
fi
mkdir -p "$STATE"
cd "$STATE"
# --daemon 让 Python 双 fork 脱离终端/会话/进程组，启动器清理进程组时不会杀掉它
python3 "$APP/CananaFileManager.py" --daemon
# 快速轮询最多 0.6 秒（daemon 双 fork 后端口通常立刻就绪）
i=0
while [ $i -lt 12 ]; do
    running && break
    sleep 0.05
    i=$((i+1))
done
if running; then
    IP=$(ip -4 addr 2>/dev/null | sed -n 's/.*inet \([0-9.]*\)\/.*/\1/p' | grep -v '^127\.' | head -1)
    echo "CananaFileManager 已启动: http://${IP:-<掌机IP>}:$HTTP_PORT/  (明文更快，无需账号密码)"
else
    echo "启动失败，看日志: $LOG"; tail -10 "$LOG"
    exit 1
fi
