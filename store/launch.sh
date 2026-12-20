#!/bin/sh
# CananaFileManager, as the Store's tile runs it: the handheld's own SDL2 menu
# (service state, addresses + QR; A starts/stops the browser server, Y toggles
# the sleep guard — 10 min idle auto-off like the web page — B exits; the bottom
# touch screen is a HUD: clock / live transfer progress / pause-resume-cancel).
# What changes (certificate, logs, pid, cache) stays in data/, kept by updates.
# If the menu cannot start at all, the server is started directly and the log
# says why, so the web page still works.
D=$(cd "$(dirname "$0")" && pwd)
export CFM_DIR="$D/data"
mkdir -p "$CFM_DIR"
LOG="$CFM_DIR/launcher.log"

note() {
    echo "$(date '+%F %T') $*" >>"$LOG" 2>/dev/null
}

# ---- PySDL2：包内 libs 优先，其次 PortMaster / 系统 ----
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
# 着色器/字体缓存写到数据分区，别去撞只读的 /root
export XDG_CACHE_HOME="$CFM_DIR/cache"
mkdir -p "$XDG_CACHE_HOME" 2>/dev/null

# 每次启动换新日志，上一次留作 menu.log.prev（排障时看崩溃那次）
[ -s "$CFM_DIR/menu.log" ] && mv -f "$CFM_DIR/menu.log" "$CFM_DIR/menu.log.prev" 2>/dev/null
: >"$CFM_DIR/menu.log" 2>/dev/null

note "=== launch: $(command -v python3) | PYTHONPATH=$PYTHONPATH"
note "    SDL_KMSDRM_FIRST=$SDL_KMSDRM_FIRST BANANA_TOP=$BANANA_TOP"
python3 -c "import sdl2, sdl2.ext, sdl2.sdlttf" 2>>"$LOG" \
    || note "!! sdl2 导入失败（上面是原始报错）"

python3 "$D/menu.py" >>"$CFM_DIR/menu.log" 2>&1
S=$?
note "menu exit=$S"

# 换面板名再试一次：有的机器只有 DSI-1 / HDMI，写死 DSI-2 时 SDL 找不到设备就黑屏退出
if [ "$S" -ne 0 ]; then
    ( unset SDL_KMSDRM_FIRST; python3 "$D/menu.py" >>"$CFM_DIR/menu.log" 2>&1 ); S=$?
    note "retry without SDL_KMSDRM_FIRST: exit=$S"
fi

# 菜单还是起不来：别让人干瞪眼，直接把服务拉起来，网页照样能用
if [ "$S" -ne 0 ]; then
    note "!! 菜单不可用，直接启动服务"
    sh "$D/start.sh" >>"$LOG" 2>&1
    note "start.sh done"
fi

exit 0
