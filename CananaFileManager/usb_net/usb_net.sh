#!/bin/sh
# CFM USB Wired Network (RNDIS USB Ethernet) controller - self-contained in CFM dir.
# Usage: usb_net.sh start|stop|status
# Only touches /sys/kernel/config/usb_gadget/banana_cfm_rndis, /sys/class/net/usbX
# and its own ko/ + data pid/log files. Never modifies kernel image, /lib, /usr/lib.

HERE=$(cd "$(dirname "$0")" && pwd)
APP=$(cd "$HERE/.." && pwd)
STATE=${CFM_DIR:-$APP/data}/usb_net
mkdir -p "$STATE" 2>/dev/null
PIDFILE="$STATE/dhcp.pid"
LOG="$STATE/dhcp.log"
GADGET=/sys/kernel/config/usb_gadget/banana_cfm_rndis
IP_ADDR="10.7.0.1"

mount -t configfs none /sys/kernel/config 2>/dev/null || true

is_running() {
    [ -d "$GADGET" ] && [ -n "$(cat "$GADGET/UDC" 2>/dev/null)" ]
}

usb_iface() {
    if [ -f "$GADGET/functions/rndis.usb0/ifname" ]; then
        cat "$GADGET/functions/rndis.usb0/ifname" 2>/dev/null
    else
        echo "usb0"
    fi
}

kill_dhcp() {
    if [ -f "$PIDFILE" ]; then
        DP=$(cat "$PIDFILE" 2>/dev/null)
        if [ -n "$DP" ] && [ -r "/proc/$DP/cmdline" ] && grep -q 'usb_dhcp.py' "/proc/$DP/cmdline" 2>/dev/null; then
            kill "$DP" 2>/dev/null
            sleep 0.3
            kill -9 "$DP" 2>/dev/null
        fi
        rm -f "$PIDFILE"
    fi
}

remove_gadget_dir() {
    [ -d "$GADGET" ] || return 0
    echo "" > "$GADGET/UDC" 2>/dev/null
    sleep 1
    rm -f "$GADGET/os_desc/c.1" "$GADGET/configs/c.1/rndis.usb0" 2>/dev/null
    rmdir "$GADGET/functions/rndis.usb0" 2>/dev/null
    rmdir "$GADGET/configs/c.1/strings/0x409" "$GADGET/configs/c.1" 2>/dev/null
    rmdir "$GADGET/strings/0x409" 2>/dev/null
    rmdir "$GADGET" 2>/dev/null
}

# Clean up legacy test gadget name if left over from experiments
cleanup_legacy_test() {
    L=/sys/kernel/config/usb_gadget/banana_rndis
    if [ -d "$L" ]; then
        echo "" > "$L/UDC" 2>/dev/null
        rm -f "$L/os_desc/c.1" "$L/configs/c.1/rndis.usb0" 2>/dev/null
        rmdir "$L/functions/rndis.usb0" "$L/configs/c.1/strings/0x409" "$L/configs/c.1" "$L/strings/0x409" "$L" 2>/dev/null
    fi
}

# Ensure BananaOS Dropbear SSH is listening on port 22 when USB wired network is turned on.
# Runtime-only: never edits /etc, init.d, or autostart config. Never kills SSH on stop (Wi-Fi SSH may be active).
ensure_ssh() {
    if netstat -lnt 2>/dev/null | grep -Eq ':22[[:space:]]'; then
        return 0
    fi
    if [ -x /usr/sbin/dropbear ] && [ -f /data/banana/ssh/host_key_ed25519 ]; then
        mkdir -p /run/banana 2>/dev/null || true
        /usr/sbin/dropbear -j -k -s -r /data/banana/ssh/host_key_ed25519 -P /run/banana/dropbear.pid >/dev/null 2>&1 || true
        sleep 0.5
    fi
}

do_start() {
    if is_running; then
        IF=$(usb_iface)
        ip link set "$IF" up 2>/dev/null
        ip addr replace ${IP_ADDR}/24 dev "$IF" 2>/dev/null
        ensure_ssh
        exit 0
    fi

    # Release UDC if our old serial bridge (ACM) is holding it; CFM web server is untouched
    if [ -f /data/banana/usb-ssh/usb-ssh-ctl.sh ]; then
        sh /data/banana/usb-ssh/usb-ssh-ctl.sh stop >/dev/null 2>&1 || true
    fi
    pkill -f 'device_bridge.py' 2>/dev/null || true
    cleanup_legacy_test

    # Pick kernel-matching bundled modules when a per-krelease subdirectory exists
    KREL=$(uname -r)
    KODIR="$HERE/ko"
    if [ -d "$HERE/ko/$KREL" ] && [ -f "$HERE/ko/$KREL/usb_f_rndis.ko" ]; then
        KODIR="$HERE/ko/$KREL"
    fi
    [ -d /sys/module/libcomposite ] || insmod "$KODIR/libcomposite.ko" 2>/dev/null || true
    [ -d /sys/module/u_ether ] || insmod "$KODIR/u_ether.ko" || { echo "insmod u_ether failed ($KODIR)"; exit 1; }
    [ -d /sys/module/usb_f_rndis ] || insmod "$KODIR/usb_f_rndis.ko" || { echo "insmod usb_f_rndis failed ($KODIR)"; exit 1; }

    remove_gadget_dir

    mkdir -p "$GADGET" || { echo "cannot create gadget dir"; exit 1; }
    echo 0x1209 > "$GADGET/idVendor"
    echo 0x0015 > "$GADGET/idProduct"
    echo 0x0100 > "$GADGET/bcdUSB"
    echo 0x0100 > "$GADGET/bcdDevice"
    echo 0xEF > "$GADGET/bDeviceClass"
    echo 0x04 > "$GADGET/bDeviceSubClass"
    echo 0x01 > "$GADGET/bDeviceProtocol"

    mkdir -p "$GADGET/strings/0x409"
    echo "BANANACFM0001" > "$GADGET/strings/0x409/serialnumber"
    echo "BananaOS" > "$GADGET/strings/0x409/manufacturer"
    echo "BananaOS CFM USB Net" > "$GADGET/strings/0x409/product"

    mkdir -p "$GADGET/configs/c.1/strings/0x409"
    echo "RNDIS" > "$GADGET/configs/c.1/strings/0x409/configuration"
    echo 500 > "$GADGET/configs/c.1/MaxPower"

    mkdir -p "$GADGET/functions/rndis.usb0"
    # EF/04/01 prevents Windows usbser from grabbing it as a COM port
    echo "ef" > "$GADGET/functions/rndis.usb0/class"
    echo "04" > "$GADGET/functions/rndis.usb0/subclass"
    echo "01" > "$GADGET/functions/rndis.usb0/protocol"

    # Microsoft OS Descriptors are mandatory for automatic native RNDIS driver binding
    echo "MSFT100" > "$GADGET/os_desc/qw_sign"
    echo "0xbc" > "$GADGET/os_desc/b_vendor_code"
    echo "1" > "$GADGET/os_desc/use"
    for d in "$GADGET/functions/rndis.usb0/os_desc/interface."*; do
        [ -d "$d" ] || continue
        echo "RNDIS" > "$d/compatible_id" 2>/dev/null || true
        echo "5162001" > "$d/sub_compatible_id" 2>/dev/null || true
    done

    ln -s "$GADGET/functions/rndis.usb0" "$GADGET/configs/c.1/rndis.usb0"
    ln -s "$GADGET/configs/c.1" "$GADGET/os_desc/c.1"

    UDC=$(ls /sys/class/udc 2>/dev/null | head -n1)
    if [ -z "$UDC" ]; then
        echo "no UDC available"
        remove_gadget_dir
        exit 1
    fi
    echo "$UDC" > "$GADGET/UDC"
    sleep 1

    IF=$(usb_iface)
    ip link set "$IF" up
    ip addr flush dev "$IF"
    ip addr add ${IP_ADDR}/24 dev "$IF"
    
    kill_dhcp
    setsid python3 "$HERE/usb_dhcp.py" "$IF" "$IP_ADDR" >"$LOG" 2>&1 < /dev/null &
    echo $! > "$PIDFILE"

    # Make sure CFM web service itself is running (bound on 0.0.0.0 -> both Wi-Fi & USB)
    if ! netstat -lnt 2>/dev/null | grep -Eq ':8081\b'; then
        sh "$APP/start.sh" >/dev/null 2>&1 || true
    fi
    # Ensure SSH is available on the USB network too (10.7.0.1:22)
    ensure_ssh
    exit 0
}

do_stop() {
    IF=$(usb_iface)
    kill_dhcp
    remove_gadget_dir
    [ -d /sys/class/net/"$IF" ] && ip link set "$IF" down 2>/dev/null
    rmmod usb_f_rndis 2>/dev/null
    rmmod u_ether 2>/dev/null
    rmmod libcomposite 2>/dev/null
    exit 0
}

do_status() {
    IF=$(usb_iface)
    EN=false; UP=false; CARRIER=false; DHCPC=false
    is_running && EN=true
    if [ -d "/sys/class/net/$IF" ]; then
        [ "$(cat /sys/class/net/$IF/operstate 2>/dev/null)" = "up" ] && UP=true
        [ "$(cat /sys/class/net/$IF/carrier 2>/dev/null)" = "1" ] && CARRIER=true
    fi
    if [ -f "$LOG" ] && grep -q 'ACK' "$LOG" 2>/dev/null; then
        DHCPC=true
    fi
    printf '{"enabled":%s,"ifname":"%s","net_up":%s,"carrier":%s,"dhcp_seen":%s}\n' "$EN" "$IF" "$UP" "$CARRIER" "$DHCPC"
}

case "$1" in
    start) do_start ;;
    stop) do_stop ;;
    status) do_status ;;
    *) echo "usage: $0 start|stop|status" >&2; exit 2 ;;
esac
