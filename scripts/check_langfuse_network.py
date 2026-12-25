"""Check network membership and fail-closed egress without sending application data."""

import json
import subprocess
from shutil import which
from typing import Any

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


def docker(*args: str) -> Any:
    executable = which("docker")
    if not executable:
        raise RuntimeError("Docker unavailable")
    return json.loads(
        subprocess.check_output(  # noqa: S603
            [executable, *args], timeout=20, text=True
        )
    )


def main() -> None:
    network = docker("network", "inspect", "--format", "{{json .}}", NETWORK)
    if (
        not network["Internal"]
        or network["EnableIPv6"]
        or network["Options"].get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated"
    ):
        raise RuntimeError("invalid network")
    for service in SERVICES:
        name = f"minhan-langfuse-{service}-1"
        memberships = docker("inspect", "--format", "{{json .NetworkSettings.Networks}}", name)
        if set(memberships) != {NETWORK} or memberships[NETWORK]["Gateway"]:
            raise RuntimeError("unexpected route")
        if service in {"web", "worker"}:
            print(service, docker("exec", name, "node", "-e", CHECK))
    print("PASS isolated services", len(SERVICES))


if __name__ == "__main__":
    main()
