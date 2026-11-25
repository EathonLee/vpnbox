"""Tests cross the same seams the callers do: ready() takes a fake run and a fake tunnel."""

import vpnbox as vpn

TUN0_UP = "3: tun0    inet 10.19.167.99/32 scope global tun0"
ENV = {"PC_HOST": "172.22.35.9"}
ACL_REDIRECT = "https://sslvpn.example/vdesk/my.acl.php3?errorcode=17&S=abc"


class FakeTunnel:
    def __init__(self, listening=True):
        self.local_port = 13389
        self.listening = listening

    def is_open(self):
        return self.listening


def runner(responses: dict):
    """Fake vm(): match the first key found in the command, record what was asked."""
    calls = []

    def run(command):
        calls.append(command)
        for key, output in responses.items():
            if key in command:
                return output
        raise AssertionError(f"unexpected command: {command}")

    run.calls = calls
    return run


def test_ready_when_whole_path_works():
    run = runner(
        {"tun0": TUN0_UP, "nc -zv": "Connection to 172.22.35.9 3389 port succeeded!"}
    )
    assert vpn.ready(ENV, FakeTunnel(), run) == vpn.Verdict(True)
    assert not any("curl" in c for c in run.calls), "ACL probe only runs on refusal"


def test_vpn_down_is_named_first():
    run = runner({"tun0": ""})
    verdict = vpn.ready(ENV, FakeTunnel(), run)
    assert not verdict.ok and "VPN is down" in verdict.reason
    assert len(run.calls) == 1


def test_acl_denial_is_recognised():
    run = runner(
        {
            "tun0": TUN0_UP,
            "nc -zv": "nc: connect ... Connection refused",
            "curl": ACL_REDIRECT,
        }
    )
    verdict = vpn.ready(ENV, FakeTunnel(), run)
    assert not verdict.ok and verdict.reason.startswith("F5 ACL denies 172.22.35.9")


def test_plain_unreachable_keeps_nc_output():
    run = runner(
        {"tun0": TUN0_UP, "nc -zv": "nc: connect ... Connection refused\n", "curl": ""}
    )
    verdict = vpn.ready(ENV, FakeTunnel(), run)
    assert (
        not verdict.ok
        and verdict.reason
        == "172.22.35.9:3389 unreachable from the VM: nc: connect ... Connection refused"
    )


def test_tunnel_not_listening_on_mac():
    run = runner({"tun0": TUN0_UP, "nc -zv": "succeeded!"})
    verdict = vpn.ready(ENV, FakeTunnel(listening=False), run)
    assert not verdict.ok and "localhost:13389" in verdict.reason


def test_tunnel_finds_listener_by_port_not_argv(monkeypatch):
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)

        class R:
            stdout = {"lsof": "4242\n", "ps": "ssh\n", "kill": ""}[cmd[0]]

        if cmd[0] == "lsof" and any(c[0] == "kill" for c in seen):
            R.stdout = ""
        return R()

    monkeypatch.setattr(vpn.subprocess, "run", fake_run)
    tunnel = vpn.Tunnel(13389)
    assert tunnel.is_open()
    tunnel.close()
    assert ["kill", "4242"] in seen
    assert all("13389:" not in " ".join(c) for c in seen if c[0] != "lsof")


def test_tunnel_refuses_to_kill_a_non_ssh_listener(monkeypatch):
    def fake_run(cmd, **kw):
        class R:
            stdout = {"lsof": "99\n", "ps": "python3\n"}[cmd[0]]

        return R()

    monkeypatch.setattr(vpn.subprocess, "run", fake_run)
    tunnel = vpn.Tunnel(13389)
    assert not tunnel.is_open()
    try:
        tunnel.close()
    except SystemExit as e:
        assert "python3" in str(e)
    else:
        raise AssertionError("close() must not kill a non-ssh listener")


LINUX_PING = """50 packets transmitted, 50 received, 0% packet loss, time 9862ms
rtt min/avg/max/mdev = 23.536/47.814/124.912/16.433 ms"""
MAC_PING = """20 packets transmitted, 20 packets received, 0.0% packet loss
round-trip min/avg/max/stddev = 28.030/43.198/61.577/10.450 ms"""
TCP_LOG = """Idle timeout is 15 minutes
Set up UDP failed; using SSL instead
Configured as 10.19.167.99, with SSL connected and DTLS disabled"""
DOCTOR_ENV = {**ENV, "VPN_HOST": "sslvpn.example"}


def healthy(**overrides):
    """Fake vm() for a working path. Specific keys go first: most commands name tun0."""
    return runner(
        {
            "mtu": "1438\n",
            "openconnect-vpn.log": TCP_LOG,
            "ping": LINUX_PING,
            "nc -zv": "succeeded!",
            "tun0": TUN0_UP,
            **overrides,
        }
    )


def by_name(checks):
    return {c.name: c for c in checks}


def test_doctor_reports_every_part_of_a_working_path():
    checks = by_name(
        vpn.diagnose(DOCTOR_ENV, FakeTunnel(), healthy(), lambda host: MAC_PING)
    )
    assert list(checks) == [
        "Mac -> gateway",
        "VPN",
        "VPN transport",
        "Idle timeout",
        "VM -> PC",
        "Path",
    ]
    assert checks["Mac -> gateway"].detail.startswith("28/43/62 ms")
    assert checks["VPN"].detail == "tun0 up, MTU 1438"
    assert checks["VM -> PC"] == vpn.Check(
        "VM -> PC", "ok", "24/48/125 ms min/avg/max, jitter 16 ms, 0% loss"
    )
    assert checks["Path"].status == "ok"


def test_doctor_flags_tcp_fallback_as_slow_not_failed():
    checks = by_name(
        vpn.diagnose(DOCTOR_ENV, FakeTunnel(), healthy(), lambda host: MAC_PING)
    )
    assert checks["VPN transport"].status == "SLOW"
    assert "15 min" in checks["Idle timeout"].detail


def test_doctor_recognises_dtls():
    assert vpn.transport("Established DTLS connection (using GnuTLS)").status == "ok"


def test_doctor_stops_at_the_vpn_when_it_is_down():
    run = runner({"tun0": ""})
    checks = vpn.diagnose(DOCTOR_ENV, FakeTunnel(), run, lambda host: MAC_PING)
    assert [c.name for c in checks] == ["Mac -> gateway", "VPN"]
    assert checks[-1].status == "FAIL" and len(run.calls) == 1


def test_doctor_warns_on_packet_loss():
    lossy = LINUX_PING.replace("50 received, 0%", "47 received, 6%")
    checks = by_name(
        vpn.diagnose(
            DOCTOR_ENV, FakeTunnel(), healthy(ping=lossy), lambda host: MAC_PING
        )
    )
    assert (
        checks["VM -> PC"].status == "WARN" and "6% loss" in checks["VM -> PC"].detail
    )


def test_doctor_tolerates_a_gateway_that_ignores_ping():
    checks = by_name(vpn.diagnose(DOCTOR_ENV, FakeTunnel(), healthy(), lambda host: ""))
    assert checks["Mac -> gateway"].status == "info"


def test_doctor_carries_the_ready_verdict_as_the_path_row():
    checks = by_name(
        vpn.diagnose(
            DOCTOR_ENV, FakeTunnel(listening=False), healthy(), lambda host: MAC_PING
        )
    )
    assert (
        checks["Path"].status == "FAIL" and "localhost:13389" in checks["Path"].detail
    )


class FakeField:
    def __init__(self, log, name):
        self.log, self.name = log, name

    def fill(self, value):
        self.log.append((self.name, "fill", value))

    def focus(self):
        self.log.append((self.name, "focus"))

    def press(self, key):
        self.log.append((self.name, "press", key))


class FakeLoginPage:
    """The login form as fill_form sees it: two selects and three text fields."""

    def __init__(self):
        self.log = []

    def locator(self, selector, has_text=None):
        page = self

        class Located:
            def select_option(self, label):
                page.log.append(("select", label))

            def all(self):
                return [FakeField(page.log, n) for n in ("user", "password", "otp")]

        return Located()


def test_login_form_is_submitted_when_password_and_otp_are_known():
    page = FakeLoginPage()
    vpn.fill_form(page, "me", "secret", "123456")
    assert ("otp", "fill", "123456") in page.log
    assert page.log[-1] == ("otp", "press", "Enter")


def test_login_form_waits_at_the_otp_when_none_is_given():
    page = FakeLoginPage()
    vpn.fill_form(page, "me", "secret")
    assert page.log[-1] == ("otp", "focus")
    assert not any(step[1] == "press" for step in page.log)


def test_login_form_is_not_submitted_without_a_password():
    page = FakeLoginPage()
    vpn.fill_form(page, "me", "", "123456")
    assert page.log[-1] == ("password", "focus")
    assert not any(step[1] == "press" for step in page.log)
