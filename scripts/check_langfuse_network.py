"""Check network membership and fail-closed egress without sending application data."""

import json
import subprocess
from shutil import which
from typing import Any

import httpx

SERVICES = ("web", "worker", "postgres", "redis", "minio", "clickhouse")
NETWORK = "minhan-langfuse_private"
# Reserved documentation addresses. A timeout/refusal is not evidence of isolation.
CHECK = """
const net = require('node:net');
const dns = require('node:dns').promises;
async function probe(host) {
  return new Promise((resolve, reject) => {
    const socket = net.connect(443,host);
    socket.once('connect', () => {socket.destroy(); reject(Error('unexpected connection'));});
    socket.setTimeout(2000, () => {socket.destroy(); reject(Error('timeout'));});
    socket.once('error', e => ['ENETUNREACH','EHOSTUNREACH','EAFNOSUPPORT'].includes(e.code)
        ? resolve(e.code) : reject(e));
  });
}
(async () => {
  await dns.lookup('postgres');
  const v4 = await probe('192.0.2.123');
  const v6 = await probe('2001:db8::1');
  const external = await Promise.all(['A','AAAA'].map(type =>
    dns.resolve('example.org',type).then(()=>'RESOLVED',e=>e.code)));
  if(!external.every(code=>['ESERVFAIL','EREFUSED'].includes(code))) throw Error('external DNS');
  console.log(JSON.stringify({v4,v6,external}));
})().catch(()=>process.exit(1));
"""


def output(*args: str) -> str:
    executable = which("docker")
    if not executable:
        raise RuntimeError("Docker unavailable")
    return subprocess.check_output(  # noqa: S603
        [executable, *args], timeout=20, text=True
    ).strip()


def docker(*args: str) -> Any:
    return json.loads(output(*args))


RELAY = "minhan-langfuse-ingress-1"
FRONT = "minhan-langfuse_frontend"


def check_relay(web: str) -> None:
    networks = docker("inspect", "--format", "{{json .NetworkSettings.Networks}}", RELAY)
    ports = docker("inspect", "--format", "{{json .HostConfig.PortBindings}}", RELAY)
    if set(networks) != {NETWORK, FRONT} or ports != {
        "3000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "3301"}]
    }:
        raise RuntimeError("relay exposure")

    def run(*args: str) -> str:
        return output("exec", RELAY, *args)

    # Require the complete allow-list, with no extra chains or early ACCEPT.
    rules = run("iptables", "-S", "OUTPUT").splitlines()
    if (
        rules
        != [
            "-P OUTPUT DROP",
            "-A OUTPUT -p tcp -m conntrack --ctstate ESTABLISHED --ctdir REPLY -j ACCEPT",
            "-A OUTPUT -d 127.0.0.1/32 -p tcp -m tcp --dport 3000 -j ACCEPT",
            f"-A OUTPUT -d {web}/32 -p tcp -m tcp --dport 3000 -j ACCEPT",
            "-A OUTPUT -j REJECT --reject-with icmp-port-unreachable",
        ]
        or run("iptables", "-S", "FORWARD") != "-P FORWARD DROP"
    ):
        raise RuntimeError("unexpected relay firewall")
    status = dict(
        line.split(":", 1) for line in run("cat", "/proc/1/status").splitlines() if ":" in line
    )
    if (
        int(status["CapBnd"], 16)
        or int(status["CapEff"], 16)
        or status["Uid"].split() != ["1000"] * 4
        or int(status["NoNewPrivs"]) != 1
    ):
        raise RuntimeError("privileged relay")
    if (
        run("cat", "/proc/net/if_inet6")
        or run("cat", "/proc/sys/net/ipv6/conf/all/disable_ipv6") != "1"
        or run("cat", "/proc/sys/net/ipv4/ip_forward") != "0"
    ):
        raise RuntimeError("unexpected route")

    def rejects() -> int:
        return int(run("iptables", "-xvnL", "OUTPUT").splitlines()[-1].split()[0])

    for probe in (
        "nc -w 2 192.0.2.123 443",
        "nslookup -type=A probe.invalid",
        "nslookup -type=AAAA probe.invalid",
    ):
        count = rejects()
        run("sh", "-ec", f"if {probe} </dev/null >/dev/null 2>&1; then exit 1; fi")
        if rejects() <= count:
            raise RuntimeError("no kernel denial")
    run("sh", "-ec", "if nc -w 2 2001:db8::1 443 </dev/null; then exit 1; fi")
    print("ingress: IPv4/DNS A+AAAA rejected by OUTPUT, IPv6 disabled, zero capabilities")

    with httpx.Client(base_url="http://127.0.0.1:3301", trust_env=False, timeout=5) as client:
        if client.get("/api/public/health").json().get("status") != "OK":
            raise RuntimeError("local health")
        if client.get("/", headers={"Host": "probe.invalid"}).status_code != 403 or client.request(
            "CONNECT", "/"
        ).status_code not in (400, 405):
            raise RuntimeError("unexpected proxy handling")
        ui = client.get("/", follow_redirects=False)
        csp = {d.strip() for d in ui.headers.get_list("content-security-policy")[-1].split(";")}
        if (
            not {
                "default-src 'none'",
                "connect-src 'self'",
                "form-action 'self'",
                "frame-ancestors 'none'",
            }
            <= csp
            or ui.headers["x-dns-prefetch-control"] != "off"
        ):
            raise RuntimeError("browser policy")
    print("loopback health, Host/CONNECT rejection and browser headers verified")


def main() -> None:
    network = docker("network", "inspect", "--format", "{{json .}}", NETWORK)
    if (
        not network["Internal"]
        or network["EnableIPv6"]
        or network["Options"].get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated"
    ):
        raise RuntimeError("invalid network")
    front = docker("network", "inspect", "--format", "{{json .}}", FRONT)
    if {c["Name"] for c in front["Containers"].values()} != {RELAY} or {
        c["Name"] for c in network["Containers"].values()
    } != {RELAY, *(f"minhan-langfuse-{s}-1" for s in SERVICES)}:
        raise RuntimeError("unknown network member")
    for service in SERVICES:
        name = f"minhan-langfuse-{service}-1"
        memberships = docker("inspect", "--format", "{{json .NetworkSettings.Networks}}", name)
        if set(memberships) != {NETWORK} or memberships[NETWORK]["Gateway"]:
            raise RuntimeError("unexpected route")
        if service == "web":
            check_relay(memberships[NETWORK]["IPAddress"])
        if service in {"web", "worker"}:
            print(service, docker("exec", name, "node", "-e", CHECK))
    print("PASS isolated services", len(SERVICES))


if __name__ == "__main__":
    main()
