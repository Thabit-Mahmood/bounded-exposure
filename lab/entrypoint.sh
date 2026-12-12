#!/bin/sh
# Start one lab router: wait for its links, start FRR and netopeer2, load the
# initial configuration of the lab model, then keep the applier running.
set -eu

while [ "$(ls /sys/class/net | grep -c -E '^(eth|ext)[0-9]+$')" -lt "${CLAB_INTFS:-0}" ]; do
    sleep 0.2
done
# The site interface stands for the router's own prefix. A dummy interface is
# enough; where the kernel has none, one end of a veth pair serves as well.
ip link add site type dummy 2>/dev/null \
    || { ip link add site type veth peer name site-peer && ip link set site-peer up; }
ip link set site up
sysctl -q -w net.ipv4.ip_forward=1

/usr/lib/frr/frrinit.sh start

mkdir -p /run/bel /var/netopeer2
cat > /tmp/server.xml <<XML
<netconf-server xmlns="urn:ietf:params:xml:ns:yang:ietf-netconf-server"><listen><endpoints>
<endpoint><name>local</name><unix xmlns="urn:cesnet:libnetconf2-netconf-server"><hidden-path/></unix></endpoint>
</endpoints></listen></netconf-server>
XML
echo '<nacm xmlns="urn:ietf:params:xml:ns:yang:ietf-netconf-acm"><enable-nacm>false</enable-nacm></nacm>' > /tmp/nacm.xml
for store in startup running; do
    sysrepocfg --import=/tmp/server.xml -d "$store" -m ietf-netconf-server
    sysrepocfg --import=/tmp/nacm.xml -d "$store" -m ietf-netconf-acm
    sysrepocfg --import=/etc/bel/router.xml -d "$store" -m bounded-exposure-lab
done
rm -f "/run/bel/$NODE.sock"
netopeer2-server -d -v1 -Ulocal:"/run/bel/$NODE.sock" &
chmod 666 "/run/bel/$NODE.sock" 2>/dev/null || true

exec /opt/venv/bin/python /opt/bounded-exposure/lab/applier.py
