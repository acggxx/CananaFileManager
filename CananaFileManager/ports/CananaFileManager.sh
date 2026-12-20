#!/bin/sh
# Ports 入口：CananaFileManager 文件管理（SDL2 菜单）。A 启动/停止，Y 防休眠（10 分钟空闲自动关），B 退出。
# 1.8：sdl2 先用包内自带的 libs（没装 PortMaster 也能起菜单）；菜单起不来就直接把服务拉起来，并写日志。
# Ports entry: CananaFileManager with the SDL2 menu. A starts/stops the server, Y toggles the
# sleep guard (off after 10 min idle), B exits. If the menu cannot start at all, the server
# is started directly and everything lands in launcher.log / menu.log.

D=${CFM_DIR:-/data/CananaFileManager}
LOG=$D/launcher.log

# 不在标准位置时（比如整包放在第二张卡上），按本脚本的实际位置推算：
#   <根>/roms/ports/CananaFileManager.sh  ->  <根>/CananaFileManager
if [ ! -f "$D/menu.py" ]; then
    R=$(cd "$(dirname "$0")/../.." 2>/dev/null && pwd)
    [ -n "$R" ] && [ -f "$R/CananaFileManager/menu.py" ] && D="$R/CananaFileManager"
    LOG=$D/launcher.log
fi
export CFM_DIR="$D"

note() {
    echo "$(date '+%F %T') $*" >>"$LOG" 2>/dev/null
}

if [ ! -f "$D/menu.py" ]; then
    echo "CananaFileManager: $D/menu.py 不存在，请把包里 CananaFileManager 目录放到 /data 下" >&2
    echo "CananaFileManager: $D/menu.py is missing, put the CananaFileManager folder under /data" >&2
    exit 1
fi
mkdir -p "$D" 2>/dev/null

# ---- PySDL2 从哪里来：包内 libs 优先，其次 PortMaster / 系统 ----
PP="$D/libs"
for p in /data/roms/ports/PortMaster/exlibs /data/portmaster-fix \
         /usr/share/banana/portmaster-fix /usr/share/banana/portmaster; do
    [ -d "$p" ] && PP="$PP:$p"
done
export PYTHONPATH="$PP${PYTHONPATH:+:$PYTHONPATH}"
export PYSDL2_DLL_PATH=/usr/lib
export SDL_VIDEODRIVER=${SDL_VIDEODRIVER:-kmsdrm}
export SDL_KMSDRM_REQUIRE_DRM_MASTER=0
export SDL_KMSDRM_FIRST=${BANANA_TOP:-DSI-2}
# 着色器缓存写到数据分区，别去撞只读的 /root（会刷一堆 Failed to create /root/.cache）
export XDG_CACHE_HOME="$D/cache"
mkdir -p "$XDG_CACHE_HOME" 2>/dev/null

# 每次启动换新日志，上一次留作 menu.log.prev（排障时要看的是崩溃那次）
[ -s "$D/menu.log" ] && mv -f "$D/menu.log" "$D/menu.log.prev" 2>/dev/null
: >"$D/menu.log" 2>/dev/null

note "=== launch: $(command -v python3) | PYTHONPATH=$PYTHONPATH"
note "    SDL_KMSDRM_FIRST=$SDL_KMSDRM_FIRST BANANA_TOP=$BANANA_TOP"
python3 -c "import sdl2, sdl2.ext, sdl2.sdlttf" 2>>"$LOG" \
    || note "!! sdl2 导入失败（上面是原始报错）"

python3 "$D/menu.py" >>"$D/menu.log" 2>&1
S=$?
note "menu exit=$S"

# 换面板名再试一次：有的机器只有 DSI-1 / HDMI，写死 DSI-2 时 SDL 找不到设备就黑屏退出
if [ "$S" -ne 0 ]; then
    ( unset SDL_KMSDRM_FIRST; python3 "$D/menu.py" >>"$D/menu.log" 2>&1 ); S=$?
    note "retry without SDL_KMSDRM_FIRST: exit=$S"
fi

# 菜单还是起不来：别让人干瞪眼，直接把服务拉起来，网页照样能用
if [ "$S" -ne 0 ]; then
    note "!! 菜单不可用，直接启动服务"
    sh "$D/start.sh" >>"$LOG" 2>&1
    note "start.sh done, listening=$(netstat -lnt 2>/dev/null | grep -c ':8444 ')"
fi

note "如果菜单闪退，把 $LOG 和 $D/menu.log 发给作者"
exit 0
