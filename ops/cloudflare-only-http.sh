#!/usr/bin/env bash
# Restringe el HTTP(S) publicado por Docker a los rangos de Cloudflare.
#
# El tráfico a puertos publicados pasa por FORWARD/DOCKER-USER, no por INPUT,
# así que ufw/iptables INPUT no lo filtran. Este script reescribe DOCKER-USER
# (Docker no escribe reglas propias ahí) y deja pasar 80/443 solo desde las
# redes de Cloudflare; el resto se descarta.
#
# Idempotente: se ejecuta al boot desde cloudflare-only-http.service y se puede
# relanzar a mano para refrescar los rangos (`systemctl restart ...`).
set -euo pipefail

PORTS="80,443"
V4_URL="https://www.cloudflare.com/ips-v4"
V6_URL="https://www.cloudflare.com/ips-v6"

# Respaldo si no hay red al arrancar (rangos publicados por Cloudflare al 2026-12-01).
FALLBACK_V4='173.245.48.0/20
103.21.244.0/22
103.22.200.0/22
103.31.4.0/22
141.101.64.0/18
108.162.192.0/18
190.93.240.0/20
188.114.96.0/20
197.234.240.0/22
198.41.128.0/17
162.158.0.0/15
104.16.0.0/13
104.24.0.0/14
172.64.0.0/13
131.0.72.0/22'

FALLBACK_V6='2400:cb00::/32
2606:4700::/32
2803:f800::/32
2405:b500::/32
2405:8100::/32
2a06:98c0::/29
2c0f:f248::/32'

fetch_ranges() {
    local url=$1 fallback=$2 out
    out=$(curl -fsS --max-time 10 "$url" 2>/dev/null | tr -d '\r' | awk 'NF && $1 !~ /^#/') || true
    if [[ -z "$out" ]]; then
        echo "aviso: no se pudo leer $url; usando rangos de respaldo" >&2
        printf '%s\n' "$fallback"
    else
        printf '%s\n' "$out"
    fi
}

apply_family() {
    local ipt=$1 ranges=$2 ifaces iface net
    if [[ $ipt == ip6tables ]]; then
        ifaces=$(ip -6 route show default | awk '{print $5}' | sort -u)
    else
        ifaces=$(ip -4 route show default | awk '{print $5}' | sort -u)
    fi
    if [[ -z "$ifaces" ]]; then
        echo "$ipt: sin ruta default, nada que filtrar"
        return
    fi
    "$ipt" -N DOCKER-USER 2>/dev/null || true
    "$ipt" -F DOCKER-USER
    for iface in $ifaces; do
        for net in $ranges; do
            "$ipt" -A DOCKER-USER -i "$iface" -p tcp -m multiport --dports "$PORTS" -s "$net" -j RETURN
        done
        "$ipt" -A DOCKER-USER -i "$iface" -p tcp -m multiport --dports "$PORTS" -j DROP
    done
    echo "$ipt: $(printf '%s\n' "$ranges" | wc -l) rangos permitidos en $ifaces (tcp/$PORTS)"
}

apply_family iptables "$(fetch_ranges "$V4_URL" "$FALLBACK_V4")"
apply_family ip6tables "$(fetch_ranges "$V6_URL" "$FALLBACK_V6")"
