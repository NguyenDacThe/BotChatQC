#!/bin/sh
set -eu

# Resolve only the Compose peer, before nginx starts. Docker's embedded
# resolver has no external upstream. Pin the same address in both rules.
web=$(getent hosts web | awk 'NR==1 {print $1}')
case "$web" in ''|*[!0-9.]*) exit 1 ;; esac
test "$(cat /proc/sys/net/ipv6/conf/all/disable_ipv6)" = 1
iptables -P OUTPUT DROP
iptables -F OUTPUT
iptables -P FORWARD DROP
iptables -A OUTPUT -p tcp -m conntrack --ctstate ESTABLISHED --ctdir REPLY -j ACCEPT
iptables -A OUTPUT -p tcp -d 127.0.0.1 --dport 3000 -j ACCEPT
iptables -A OUTPUT -p tcp -d "$web" --dport 3000 -j ACCEPT
iptables -A OUTPUT -j REJECT
sed "s/@web@/$web/g" /opt/nginx.conf > /tmp/nginx.conf
exec setpriv --reuid=1000 --regid=1000 --clear-groups --bounding-set=-all \
  --no-new-privs nginx -e stderr -c /tmp/nginx.conf -g 'daemon off;'