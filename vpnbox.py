#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright>=1.45"]
# ///
"""Connect to the office PC through the VPN in the Lima VM.

./vpnbox.py up      log in (you type the OTP), connect the VPN, open the tunnel
./vpnbox.py up OTP  the same, with the OTP filled in and submitted for you
./vpnbox.py down    close the tunnel, disconnect the VPN
./vpnbox.py doctor  measure the whole path and report each part, changing nothing
"""

import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

VM = "vpn"
SSH = ["ssh", "-F", str(Path.home() / f".lima/{VM}/ssh.config")]
SSH_HOST = f"lima-{VM}"
LOCAL_PORT = 13389
LOG_FILE = "/var/log/openconnect-vpn.log"

REASON = "廠商程式開發/問題處理"
AUTH_METHOD = "LocalDB"
TEXT_FIELDS = "input:visible:not([type=submit]):not([type=button])"


def load_env() -> dict:
    env = {}
    for line in (Path(__file__).parent / ".env").read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.startswith("#"):
            env[key.strip()] = value.strip().strip("\"'")
    if missing := [
        k for k in ("VPN_HOST", "PC_HOST", "VPN_USERNAME") if not env.get(k)
    ]:
        sys.exit(f".env: fill in {', '.join(missing)}")
    env["VPN_HOST"] = env["VPN_HOST"].removeprefix("https://").strip("/")
    return env


def vm(command: str, stdin: str | None = None) -> str:
    """Run a command inside the VM and return its output."""
    return subprocess.run(
        [*SSH, SSH_HOST, command], input=stdin, capture_output=True, text=True
    ).stdout


def vpn_is_up() -> bool:
    return "inet " in vm("ip -4 -o addr show tun0")


def fill_form(page, username: str, password: str, otp: str = "") -> None:
    """Fill what is known, then submit if nothing is missing, else put the cursor there."""
    page.locator("select", has_text=REASON).select_option(label=REASON)
    page.locator("select", has_text=AUTH_METHOD).select_option(label=AUTH_METHOD)
    user_field, password_field, otp_field = page.locator(TEXT_FIELDS).all()
    user_field.fill(username)
    password_field.fill(password)
    otp_field.fill(otp)
    if password and otp:
        otp_field.press("Enter")
    else:
        (otp_field if password else password_field).focus()


def login(env: dict, otp: str = "") -> str:
    """Log in with Chrome and return the MRHSession cookie."""
    password = env.get("VPN_PASSWORD", "")
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=False)
        page = browser.new_page()
        try:
            page.goto(f"https://{env['VPN_HOST']}/")
            fill_form(page, env["VPN_USERNAME"], password, otp)
            if password and otp:
                print("OTP submitted. If the page rejects it, type a new one there.")
            else:
                print("Finish the login in the Chrome window and press Enter.")
            page.wait_for_url(
                lambda url: "/vdesk/webtop" in url, wait_until="commit", timeout=0
            )
            cookies = {c["name"]: c["value"] for c in page.context.cookies()}
        except PlaywrightError:
            sys.exit("Login window was closed before the login finished: not connected")
    return cookies["MRHSession"]


def connect_vpn(host: str, cookie: str) -> None:
    openconnect = (
        f"openconnect --protocol=f5 --cookie-on-stdin --background https://{host}"
    )
    vm(f"sudo sh -c '{openconnect} >{LOG_FILE} 2>&1'", stdin=f"MRHSession={cookie}\n")
    for _ in range(20):
        if vpn_is_up():
            return
        time.sleep(1)
    sys.exit("VPN did not come up:\n" + vm(f"sudo tail -n 20 {LOG_FILE}"))


class Tunnel:
    """An ssh port forward from the Mac to a host behind the VM, keyed on the local port.

    close() and is_open() find the forward by who is listening on the port, so they
    keep working after the target changes. open() always closes any previous forward.
    """

    def __init__(self, local_port: int):
        self.local_port = local_port

    def _listener(self) -> tuple[int, str] | None:
        """(pid, command name) of whatever listens on the local port, or None."""
        out = subprocess.run(
            ["lsof", "-ti", f"tcp:{self.local_port}", "-sTCP:LISTEN"],
            capture_output=True,
            text=True,
        ).stdout.split()
        if not out:
            return None
        pid = int(out[0])
        name = subprocess.run(
            ["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True
        ).stdout.strip()
        return pid, name

    def is_open(self) -> bool:
        listener = self._listener()
        return listener is not None and listener[1].endswith("ssh")

    def close(self) -> None:
        listener = self._listener()
        if listener is None:
            return
        pid, name = listener
        if not name.endswith("ssh"):
            sys.exit(
                f"port {self.local_port} is held by {name} (pid {pid}), not a tunnel"
            )
        subprocess.run(["kill", str(pid)])
        for _ in range(20):
            if self._listener() is None:
                return
            time.sleep(0.1)

    def open(self, target_host: str, target_port: int = 3389) -> None:
        self.close()
        subprocess.run(
            [
                *SSH,
                "-o",
                "ControlMaster=no",
                "-o",
                "ControlPath=none",
                "-o",
                "ExitOnForwardFailure=yes",
                "-f",
                "-N",
                "-L",
                f"{self.local_port}:{target_host}:{target_port}",
                SSH_HOST,
            ],
            check=True,
        )


@dataclass
class Verdict:
    ok: bool
    reason: str = ""


ACL_PAGE = "my.acl.php3"


def ready(env: dict, tunnel: Tunnel, run=None) -> Verdict:
    """Check the whole path: VPN up, VM can reach the PC, tunnel listening on the Mac."""
    run = run or vm
    if "inet " not in run("ip -4 -o addr show tun0"):
        return Verdict(False, "VPN is down: no address on tun0")
    pc = env["PC_HOST"]
    probe = run(f"nc -zv -w5 {pc} 3389 2>&1")
    if "succeeded" not in probe:
        redirect = run(f"curl -s -m 5 -o /dev/null -w '%{{redirect_url}}' http://{pc}/")
        if ACL_PAGE in redirect:
            return Verdict(
                False,
                f"F5 ACL denies {pc}: check PC_HOST in .env, or ask IT "
                f"which ACL this account gets",
            )
        return Verdict(False, f"{pc}:3389 unreachable from the VM: {probe.strip()}")
    if not tunnel.is_open():
        return Verdict(False, f"nothing is listening on localhost:{tunnel.local_port}")
    return Verdict(True)


@dataclass
class Check:
    name: str
    status: str  # ok, info, SLOW, WARN or FAIL
    detail: str


RTT = re.compile(r"= ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+) ms")
LOSS = re.compile(r"([\d.]+)% packet loss")
IDLE = re.compile(r"Idle timeout is (\d+) minutes")


def latency(name: str, ping_output: str, missing: str = "FAIL") -> Check:
    """Turn the summary of `ping -q` (Linux or macOS) into a Check."""
    rtt = RTT.search(ping_output)
    if not rtt:
        return Check(name, missing, "no ping reply")
    low, avg, high, jitter = (round(float(x)) for x in rtt.groups())
    loss = LOSS.search(ping_output)
    lost = float(loss.group(1)) if loss else 0.0
    return Check(
        name,
        "WARN" if lost else "ok",
        f"{low}/{avg}/{high} ms min/avg/max, jitter {jitter} ms, {lost:g}% loss",
    )


def transport(log: str) -> Check:
    """Say whether openconnect carries the VPN over UDP (DTLS) or fell back to TCP."""
    name = "VPN transport"
    if "DTLS disabled" in log or "using SSL instead" in log:
        return Check(
            name, "SLOW", "TLS over TCP, DTLS not established: RDP runs TCP-in-TCP"
        )
    if "Established DTLS" in log:
        return Check(name, "ok", "DTLS over UDP")
    return Check(name, "info", f"no transport line in {LOG_FILE}")


def ping_from_mac(host: str) -> str:
    return subprocess.run(
        ["ping", "-c", "20", "-i", "0.2", "-q", host], capture_output=True, text=True
    ).stdout


def diagnose(env: dict, tunnel: Tunnel, run=None, ping=None) -> list[Check]:
    """Measure each part of the path. Read-only: stops at the VPN row if the VPN is down."""
    run, ping = run or vm, ping or ping_from_mac
    # Baseline outside the tunnel: jitter here is the internet path, not the VM.
    checks = [latency("Mac -> gateway", ping(env["VPN_HOST"]), missing="info")]
    if "inet " not in run("ip -4 -o addr show tun0"):
        return [*checks, Check("VPN", "FAIL", "no address on tun0")]
    checks.append(
        Check("VPN", "ok", f"tun0 up, MTU {run('cat /sys/class/net/tun0/mtu').strip()}")
    )
    log = run(f"sudo cat {LOG_FILE}")
    checks.append(transport(log))
    if idle := IDLE.search(log):
        checks.append(
            Check(
                "Idle timeout",
                "info",
                f"gateway drops an idle session after {idle[1]} min",
            )
        )
    checks.append(
        latency("VM -> PC", run(f"ping -c 50 -i 0.2 -q {env['PC_HOST']} 2>&1"))
    )
    verdict = ready(env, tunnel, run)
    checks.append(
        Check(
            "Path",
            "ok" if verdict.ok else "FAIL",
            verdict.reason
            or f"PC:3389 reachable, tunnel listening on localhost:{tunnel.local_port}",
        )
    )
    return checks


def vm_status() -> str:
    return subprocess.run(
        ["limactl", "list", VM, "--format", "{{.Status}}"],
        capture_output=True,
        text=True,
    ).stdout.strip()


def doctor() -> None:
    env = load_env()
    if vm_status() != "Running":
        sys.exit(f"VM {VM} is not running: ./vpnbox.py up")
    checks = diagnose(env, Tunnel(LOCAL_PORT))
    for check in checks:
        detail = check.detail
        for key in ("VPN_HOST", "PC_HOST"):  # keep real addresses out of the output
            detail = detail.replace(env[key], f"<{key}>")
        print(f"{check.name:<15} {check.status:<5} {detail}")
    if any(check.status == "FAIL" for check in checks):
        sys.exit(1)


def up(otp: str = "") -> None:
    env = load_env()
    if vm_status() != "Running":
        subprocess.run(["limactl", "start", VM], check=True)
    if not vpn_is_up():
        connect_vpn(env["VPN_HOST"], login(env, otp))
    tunnel = Tunnel(LOCAL_PORT)
    tunnel.open(env["PC_HOST"])
    verdict = ready(env, tunnel)
    if not verdict.ok:
        sys.exit(f"Not ready: {verdict.reason}")
    print(f"Ready: localhost:{LOCAL_PORT}")
    subprocess.run(["open", "-a", "Windows App"])


def down() -> None:
    Tunnel(LOCAL_PORT).close()
    vm("sudo pkill -INT -x openconnect")  # SIGINT also logs the session off
    print("Disconnected")


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["up"]:
            up()
        case ["up", otp] if otp.isdigit():
            up(otp)
        case ["down"]:
            down()
        case ["doctor"]:
            doctor()
        case _:
            sys.exit(__doc__)
