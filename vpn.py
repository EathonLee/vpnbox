#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright>=1.45"]
# ///
"""Connect to the office PC through the VPN in the Lima VM.

    ./vpn.py up      log in (you type the OTP), connect the VPN, open the tunnel
    ./vpn.py down    close the tunnel, disconnect the VPN
"""

import subprocess
import sys
import time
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
    if missing := [k for k in ("VPN_HOST", "PC_HOST", "VPN_USERNAME") if not env.get(k)]:
        sys.exit(f".env: fill in {', '.join(missing)}")
    env["VPN_HOST"] = env["VPN_HOST"].removeprefix("https://").strip("/")
    return env


def vm(command: str, stdin: str | None = None) -> str:
    """Run a command inside the VM and return its output."""
    return subprocess.run([*SSH, SSH_HOST, command], input=stdin,
                          capture_output=True, text=True).stdout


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
        page.wait_for_url(lambda url: "/vdesk/webtop" in url, wait_until="commit", timeout=0)
        cookies = {c["name"]: c["value"] for c in page.context.cookies()}
    return cookies["MRHSession"]


def connect_vpn(host: str, cookie: str) -> None:
    openconnect = f"openconnect --protocol=f5 --cookie-on-stdin --background https://{host}"
    vm(f"sudo sh -c '{openconnect} >{LOG_FILE} 2>&1'", stdin=f"MRHSession={cookie}\n")
    for _ in range(20):
        if vpn_is_up():
            return
        time.sleep(1)
    sys.exit("VPN did not come up:\n" + vm(f"sudo tail -n 20 {LOG_FILE}"))


def tunnel_spec(env: dict) -> str:
    return f"{LOCAL_PORT}:{env['PC_HOST']}:3389"


def close_tunnel(env: dict) -> None:
    subprocess.run(["pkill", "-f", tunnel_spec(env)])


def open_tunnel(env: dict) -> None:
    close_tunnel(env)
    subprocess.run([*SSH, "-o", "ControlMaster=no", "-o", "ControlPath=none",
                    "-o", "ExitOnForwardFailure=yes", "-f", "-N",
                    "-L", tunnel_spec(env), SSH_HOST], check=True)


def up() -> None:
    env = load_env()
    status = subprocess.run(["limactl", "list", VM, "--format", "{{.Status}}"],
                            capture_output=True, text=True).stdout.strip()
    if status != "Running":
        subprocess.run(["limactl", "start", VM], check=True)
    if not vpn_is_up():
        connect_vpn(env["VPN_HOST"], login(env))
    open_tunnel(env)
    print(f"Ready: localhost:{LOCAL_PORT}")
    subprocess.run(["open", "-a", "Windows App"])


def down() -> None:
    close_tunnel(load_env())
    vm("sudo pkill -INT -x openconnect")  # SIGINT also logs the session off
    print("Disconnected")


if __name__ == "__main__":
    commands = {"up": up, "down": down}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    commands[sys.argv[1]]()
