#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright>=1.45"]
# ///
"""Connect to the office PC through the VPN in the Lima VM.

./vpnbox.py up      log in (you type the OTP), connect the VPN, open the tunnel
./vpnbox.py down    close the tunnel, disconnect the VPN
"""

import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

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


def fill_form(page, username: str, password: str) -> None:
    """Fill everything except the OTP and put the cursor where typing continues."""
    page.locator("select", has_text=REASON).select_option(label=REASON)
    page.locator("select", has_text=AUTH_METHOD).select_option(label=AUTH_METHOD)
    user_field, password_field, otp_field = page.locator(TEXT_FIELDS).all()
    user_field.fill(username)
    password_field.fill(password)
    (otp_field if password else password_field).focus()


def login(env: dict) -> str:
    """Log in with Chrome and return the MRHSession cookie."""
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=False)
        page = browser.new_page()
        page.goto(f"https://{env['VPN_HOST']}/")
        fill_form(page, env["VPN_USERNAME"], env.get("VPN_PASSWORD", ""))
        print("Type the OTP in the Chrome window and press Enter.")
        page.wait_for_url(
            lambda url: "/vdesk/webtop" in url, wait_until="commit", timeout=0
        )
        cookies = {c["name"]: c["value"] for c in page.context.cookies()}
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


def up() -> None:
    env = load_env()
    status = subprocess.run(
        ["limactl", "list", VM, "--format", "{{.Status}}"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    if status != "Running":
        subprocess.run(["limactl", "start", VM], check=True)
    if not vpn_is_up():
        connect_vpn(env["VPN_HOST"], login(env))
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
    commands = {"up": up, "down": down}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    commands[sys.argv[1]]()
