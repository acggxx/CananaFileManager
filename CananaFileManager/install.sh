#!/bin/sh
# CananaFileManager 一键安装（在掌机上以 root 运行）
#   tar xzf CananaFileManager-1.0.25.tar.gz -C /data
#   sh /data/CananaFileManager/install.sh
# 会自动安装到 /data/CananaFileManager、装好 Ports 入口和图标、然后启动服务。
set -e

SRC=$(cd "$(dirname "$0")" && pwd)
DST=/data/CananaFileManager
PORTS=/data/roms/ports

echo "== CananaFileManager 安装 =="
echo "源目录: $SRC"

# 装到别处时（DST 与 SRC 不同）先把自己整个拷过去（含 libs/ 里的 sdl2、fonts/、cert/）
if [ "$SRC" != "$DST" ]; then
    mkdir -p "$DST"
    cp -rf "$SRC/." "$DST/" 2>/dev/null || true
fi

# 证书：已有就保留（避免覆盖自己生成过的），没有就用包里的
if [ ! -f "$DST/cert/cert.pem" ]; then
    mkdir -p "$DST/cert"
    cp -f "$SRC/cert/cert.pem" "$SRC/cert/key.pem" "$DST/cert/"
    echo "已安装自签证书（10 年有效）"
else
    echo "保留已有证书"
fi

# Ports 入口 + 图标：压缩包解到 /data 时在 ../roms/ports；单独装时在 $SRC/ports、$SRC/images
find_file() {
    for f in "$@"; do
        [ -f "$f" ] && { echo "$f"; return 0; }
    done
    return 1
}

if [ -d "$PORTS" ]; then
    mkdir -p "$PORTS/images"
    S=$(find_file "$SRC/../roms/ports/CananaFileManager.sh" "$SRC/ports/CananaFileManager.sh" "$PORTS/CananaFileManager.sh")
    if [ -n "$S" ] && [ "$S" != "$PORTS/CananaFileManager.sh" ]; then
        cp -f "$S" "$PORTS/CananaFileManager.sh"
    fi
    chmod +x "$PORTS/CananaFileManager.sh" 2>/dev/null || true
    P=$(find_file "$SRC/../roms/ports/images/CananaFileManager.png" "$SRC/images/CananaFileManager.png" "$PORTS/images/CananaFileManager.png")
    [ -n "$P" ] && [ "$P" != "$PORTS/images/CananaFileManager.png" ] && cp -f "$P" "$PORTS/images/"
    echo "已装 Ports 入口：Ports -> CananaFileManager"
else
    echo "没找到 $PORTS，跳过菜单入口（网页功能不受影响）"
fi

chmod +x "$DST/start.sh" "$DST/stop.sh" "$PORTS/CananaFileManager.sh" 2>/dev/null || true

sh "$DST/stop.sh" >/dev/null 2>&1 || true
sh "$DST/start.sh"

IP=$(ip -4 addr 2>/dev/null | sed -n 's/.*inet \([0-9.]*\)\/.*/\1/p' | grep -v '^127\.' | head -1)
echo
echo "安装完成。电脑浏览器打开（推荐第一个，明文更快、无证书提示）："
echo "  http://${IP:-<掌机IP>}:8081/"
echo "  https://${IP:-<掌机IP>}:8444/   (首次要过证书提示：高级 -> 继续访问)"
