#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright>=1.45"]
# ///
"""Connect to the office PC through the VPN in the Lima VM.

./vpnbox.py up      log in (you type the OTP), connect the VPN, open the tunnel;
                    with VPN_OTP_ITEM in .env, 1Password supplies the OTP instead
./vpnbox.py up OTP  the same, with the OTP filled in and submitted for you;
                    if the VPN is up but its session is dead, logs in again with the OTP
./vpnbox.py down    close the tunnel, disconnect the VPN
./vpnbox.py doctor  measure the whole path and report each part, changing nothing
"""

import fcntl
import hashlib
import re
import subprocess
import sys
import tempfile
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
LOCK_FILE = Path(tempfile.gettempdir()) / "vpnbox-up.lock"
SPENT_FILE = Path(tempfile.gettempdir()) / "vpnbox-spent-otp"

REASON = "廠商程式開發/問題處理"
AUTH_METHOD = "LocalDB"
TEXT_FIELDS = "input:visible:not([type=submit]):not([type=button])"
CONTINUE_LINK = "a:has-text('Click here to continue')"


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


def pass_os_notice(page) -> None:
    """Click through the page that only says 'Your OS is: MacOS', when it comes first."""
    page.locator(f"{CONTINUE_LINK}, {TEXT_FIELDS}").first.wait_for()
    link = page.locator(CONTINUE_LINK)
    if link.count():
        link.click()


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
            pass_os_notice(page)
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


class Vpn:
    """The openconnect session inside the VM. Up when tun0 has an address.

    connect() covers the whole login, so the cookie never leaves this class. It also
    remembers a submitted OTP: a one-time code sent twice is a failed login, and
    failed logins lock the account.
    """

    def __init__(self, run=None, spent_file: Path = SPENT_FILE):
        self.run = run or vm
        self.spent_file = spent_file

    def is_up(self) -> bool:
        return "inet " in self.run("ip -4 -o addr show tun0")

    def has_used(self, otp: str) -> bool:
        return self.spent_file.exists() and self.spent_file.read_text() == _digest(otp)

    def connect(self, env: dict, otp: str = "") -> None:
        if otp and env.get("VPN_PASSWORD"):  # only then is the form submitted
            self.spent_file.write_text(_digest(otp))
        cookie = login(env, otp)
        openconnect = (
            "openconnect --protocol=f5 --cookie-on-stdin --background "
            f"https://{env['VPN_HOST']}"
        )
        self.run(
            f"sudo sh -c '{openconnect} >{LOG_FILE} 2>&1'",
            stdin=f"MRHSession={cookie}\n",
        )
        for _ in range(20):
            if self.is_up():
                return
            time.sleep(1)
        sys.exit("VPN did not come up:\n" + self.run(f"sudo tail -n 20 {LOG_FILE}"))

    def disconnect(self) -> None:
        """Stop openconnect and wait until its process is gone, so a new login starts clean.

        SIGINT logs the session off. SIGTERM and SIGKILL are for a process that hangs.
        """
        for sig in ("INT", "TERM", "KILL"):
            self.run(f"sudo pkill -{sig} -x openconnect")
            for _ in range(10):
                # "gone" is positive proof: a failed ssh returns nothing, which is not "down".
                if "gone" in self.run("pgrep -x openconnect >/dev/null || echo gone"):
                    return
                time.sleep(0.5)
        sys.exit(
            "VPN did not go down: could not confirm that openconnect stopped in the VM"
        )


def _digest(otp: str) -> str:
    return hashlib.sha256(otp.encode()).hexdigest()


def otp_from_1password(
    item: str, spent=lambda otp: False, run=subprocess.run, sleep=time.sleep
) -> str:
    """Ask the 1Password CLI for the item's current code; 1Password asks for Touch ID.

    A code that was already submitted is still current for up to 30 seconds, so this
    waits for the next one rather than hand back a code that would be a failed login.
    """
    for _ in range(18):  # 36 s: longer than one code lives
        try:
            result = run(
                ["op", "item", "get", item, "--otp"],
                capture_output=True,
                text=True,
                timeout=60,
            )
        except FileNotFoundError:
            sys.exit(
                "Not connected: VPN_OTP_ITEM is set but the 1Password CLI (op) is "
                "not installed: brew install 1password-cli"
            )
        except subprocess.TimeoutExpired:
            sys.exit("Not connected: 1Password did not answer within 60 s")
        code = result.stdout.strip()
        if result.returncode or not code.isdigit():
            sys.exit(
                "Not connected: 1Password gave no OTP for VPN_OTP_ITEM: "
                + (result.stderr.strip() or "no code in its answer")
            )
        if not spent(code):
            return code
        sleep(2)
    sys.exit("Not connected: 1Password kept giving a code that was already submitted")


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
        ssh = subprocess.run(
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
        )
        if ssh.returncode:
            # Not check=True: its traceback would print the target host unmasked.
            sys.exit(f"Tunnel did not open: ssh exited with {ssh.returncode}")


@dataclass
class Verdict:
    ok: bool
    reason: str = ""
    timed_out: bool = False  # the VPN is up yet the PC gave no answer at all


ACL_PAGE = "my.acl.php3"


def ready(env: dict, tunnel: Tunnel, run=None) -> Verdict:
    """Check the whole path: VPN up, VM can reach the PC, tunnel listening on the Mac."""
    run = run or vm
    if "inet " not in run("ip -4 -o addr show tun0"):
        return Verdict(False, "VPN is down: no address on tun0")
    pc = env["PC_HOST"]
    # 3 s, not longer: when this decides on a new login, a 30-second OTP is ticking.
    probe = run(f"nc -zv -w3 {pc} 3389 2>&1")
    unreachable = f"{pc}:3389 unreachable from the VM: {probe.strip()}"
    if "timed out" in probe:
        # An ACL denial is an instant refusal, so silence needs no second question.
        return Verdict(False, unreachable, timed_out=True)
    if "succeeded" not in probe:
        redirect = run(f"curl -s -m 5 -o /dev/null -w '%{{redirect_url}}' http://{pc}/")
        if ACL_PAGE in redirect:
            return Verdict(
                False,
                f"F5 ACL denies {pc}: check PC_HOST in .env, or ask IT "
                f"which ACL this account gets",
            )
        return Verdict(False, unreachable)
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


IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


def mask(env: dict, text: str) -> str:
    """Keep real hosts out of what is printed: the names in .env, then any other address."""
    for key in ("VPN_HOST", "PC_HOST"):
        text = re.sub(re.escape(env[key]), f"<{key}>", text, flags=re.IGNORECASE)
    return IPV4.sub("<IP>", text)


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
        print(f"{check.name:<15} {check.status:<5} {mask(env, check.detail)}")
    if any(check.status == "FAIL" for check in checks):
        sys.exit(1)


def hold_lock(path: Path = LOCK_FILE):
    """Allow one `up` at a time; the lock lasts as long as the returned file stays open.

    A second login beside one still waiting in Chrome risks a spent OTP and two VPNs.
    """
    lock = path.open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(
            "ALREADY RUNNING: another `vpnbox.py up` has not finished, so nothing "
            "was submitted. If its Chrome window is waiting, type the OTP there."
        )
    return lock


def bring_up(env: dict, otp: str, vpn, tunnel, probe=None, fetch_otp=None) -> None:
    """Connect whatever is missing until the path is Ready, or exit naming what is not.

    A stale session (see CONTEXT.md) is replaced only when there is an OTP for the new
    login: one that was given, or one fetch_otp can get. The OTP lasts 30 seconds, so
    one short probe decides: giving an OTP while the VPN is up already says the user
    thinks it is broken.

    fetch_otp takes vpn.has_used and returns a code that was not submitted before. It
    is called only when a login is certain, because it asks the user for Touch ID.
    """
    probe = probe or ready

    def login_otp() -> str:
        if not otp:
            return fetch_otp(vpn.has_used) if fetch_otp else ""
        if vpn.has_used(otp):
            sys.exit(
                "Not connected: this OTP was already submitted once, and sending it "
                "again would be a failed login. Send a new one."
            )
        return otp

    fresh = not vpn.is_up()
    if fresh:
        vpn.connect(env, login_otp())
    tunnel.open(env["PC_HOST"])
    verdict = probe(env, tunnel)
    if not fresh and verdict.timed_out:
        # A session can die while tun0 keeps its address; only a new login revives it.
        if not otp and not fetch_otp:
            sys.exit(
                f"Not ready: {verdict.reason}\n"
                "The VPN was already up, so its session may be dead: "
                "./vpnbox.py up <OTP> logs in again"
            )
        new_otp = login_otp()  # before the session is dropped, in case there is none
        print("VPN was up but the PC does not answer: reconnecting with the OTP.")
        tunnel.close()
        vpn.disconnect()
        vpn.connect(env, new_otp)
        fresh = True
        tunnel.open(env["PC_HOST"])
        verdict = probe(env, tunnel)
    if not verdict.ok:
        hint = (
            "\nThis is a fresh VPN session, so the PC itself is not answering: "
            "another OTP will not help"
            if fresh and verdict.timed_out
            else ""
        )
        sys.exit(f"Not ready: {verdict.reason}{hint}")


def up(otp: str = "") -> None:
    env = load_env()
    item = env.get("VPN_OTP_ITEM")
    fetch_otp = (lambda spent: otp_from_1password(item, spent)) if item else None
    try:
        with hold_lock():
            if vm_status() != "Running":
                subprocess.run(["limactl", "start", VM], check=True)
            bring_up(env, otp, Vpn(), Tunnel(LOCAL_PORT), fetch_otp=fetch_otp)
    except SystemExit as stop:
        # Failure text quotes nc and openconnect, which name the hosts.
        sys.exit(mask(env, stop.code) if isinstance(stop.code, str) else stop.code)
    print(f"Ready: localhost:{LOCAL_PORT}")
    subprocess.run(["open", "-a", "Windows App"])


def down() -> None:
    Tunnel(LOCAL_PORT).close()
    if vm_status() == "Running":
        Vpn().disconnect()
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
