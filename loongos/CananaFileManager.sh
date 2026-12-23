#!/bin/sh
# MiniLoong Pocket 1 / LoongOS Ports launcher for CananaFileManager (CFM-LOONGOS).
# 界面：SDL2 菜单（A 启动/停止服务，Y 防休眠，B 退出）；每次打开会自动启动网页服务。
# 菜单起不来时直接把网页服务拉起来（日志写到 /userdata/CananaFileManager/launcher.log）。
set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="${SCRIPT_DIR}/cfm_app"
if [ ! -d "$APP_DIR" ]; then
    for d in /mnt/sdcard/roms/ports/cfm_app /mnt/mmc/roms/ports/cfm_app; do
        if [ -d "$d" ]; then APP_DIR="$d"; break; fi
    done
fi

case "$SCRIPT_DIR" in
    /mnt/mmc/*)
        CARD="/mnt/mmc"
        EXTRA_CARD="/mnt/sdcard"
        ;;
    *)
        CARD="/mnt/sdcard"
        EXTRA_CARD=""
        if [ -d /mnt/mmc ]; then EXTRA_CARD="/mnt/mmc"; fi
        ;;
esac

# 状态目录（日志、证书、网页配置 cfm_media_dest.json、pid）放可写且持久化的内置存储
if [ -d /userdata ] && [ -w /userdata ]; then
    export CFM_DIR="/userdata/CananaFileManager"
elif [ -d /mnt/data ] && [ -w /mnt/data ]; then
    export CFM_DIR="/mnt/data/CananaFileManager"
else
    export CFM_DIR="${APP_DIR}/data"
fi
mkdir -p "$CFM_DIR" 2>/dev/null
LOG="$CFM_DIR/launcher.log"

note() {
    echo "$(date '+%F %T') $*" >>"$LOG" 2>/dev/null
}

if [ ! -f "$APP_DIR/menu.py" ] || [ ! -f "$APP_DIR/CananaFileManager.py" ]; then
    echo "CananaFileManager: $APP_DIR/menu.py 不存在，请把压缩包里的 CananaFileManager.sh、cfm_app、media 放回 roms/ports/" >&2
    exit 1
fi

# ---- PySDL2：包内 libs 优先（纯 Python 绑定），系统 /usr/lib 提供 libSDL2 ----
PP="$APP_DIR/libs"
for p in "$CARD/roms/ports/PortMaster/exlibs" "$CARD/roms/ports/PortMaster" \
         /mnt/sdcard/roms/ports/PortMaster/exlibs /usr/lib; do
    [ -d "$p" ] && PP="$PP:$p"
done
export PYTHONPATH="$PP${PYTHONPATH:+:$PYTHONPATH}"
export PYSDL2_DLL_PATH=/usr/lib
export PYTHONDONTWRITEBYTECODE=1
unset LD_PRELOAD

# 迷你龙 LoongOS 跑的是 Wayland 合成器（/run/wayland-0）；找不到才退回 KMSDRM
if [ -e /run/wayland-0 ] || [ -e /var/run/wayland-0 ]; then
    export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/var/run}"
    export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
    export SDL_VIDEODRIVER="${SDL_VIDEODRIVER:-wayland}"
else
    export SDL_VIDEODRIVER="${SDL_VIDEODRIVER:-kmsdrm}"
    export SDL_KMSDRM_REQUIRE_DRM_MASTER=0
fi
export SDL_AUDIODRIVER="${SDL_AUDIODRIVER:-alsa}"
export SDL_EGL_LIBRARY="${SDL_EGL_LIBRARY:-/usr/lib/libEGL.so.1}"
export SDL_VIDEO_GL_DRIVER="${SDL_VIDEO_GL_DRIVER:-/usr/lib/libGLESv2.so.2}"
export XDG_CACHE_HOME="$CFM_DIR/cache"
mkdir -p "$XDG_CACHE_HOME" 2>/dev/null

# 每次启动换新日志，上一次留作 menu.log.prev
[ -s "$CFM_DIR/menu.log" ] && mv -f "$CFM_DIR/menu.log" "$CFM_DIR/menu.log.prev" 2>/dev/null
: >"$CFM_DIR/menu.log" 2>/dev/null

note "=== launch: $(command -v python3) | PYTHONPATH=$PYTHONPATH"
note "    SDL_VIDEODRIVER=$SDL_VIDEODRIVER WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-} XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR"
python3 -c "import sdl2, sdl2.ext, sdl2.sdlttf" 2>>"$LOG" \
    || note "!! sdl2 导入失败（上面是原始报错）"

python3 "$APP_DIR/menu.py" >>"$CFM_DIR/menu.log" 2>&1
S=$?
note "menu exit=$S"

# 菜单起不来（没有可用显示/手柄等）：别让人干瞪眼，直接把网页服务拉起来
if [ "$S" -ne 0 ]; then
    note "!! 菜单不可用，直接启动服务"
    sh "$APP_DIR/start.sh" >>"$LOG" 2>&1
    note "start.sh done"
fi

note "如果菜单闪退，把 $LOG 和 $CFM_DIR/menu.log 发给作者"
exit 0
