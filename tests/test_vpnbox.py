"""Tests cross the same seams the callers do.

ready() and diagnose() take a fake run and a fake tunnel; bring_up() takes a fake VPN,
a fake tunnel and a fake probe; Vpn takes a fake run.
"""

import pytest

import vpnbox as vpn

TUN0_UP = "3: tun0    inet 198.51.100.99/32 scope global tun0"
ENV = {"PC_HOST": "192.0.2.9"}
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

    def run(command, stdin=None):
        calls.append(command)
        for key, output in responses.items():
            if key in command:
                return output
        raise AssertionError(f"unexpected command: {command}")

    run.calls = calls
    return run


def test_ready_when_whole_path_works():
    run = runner(
        {"tun0": TUN0_UP, "nc -zv": "Connection to 192.0.2.9 3389 port succeeded!"}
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
    assert not verdict.ok and verdict.reason.startswith("F5 ACL denies 192.0.2.9")
    assert not verdict.timed_out, "the gateway answered, so the session is alive"


def test_plain_unreachable_keeps_nc_output():
    run = runner(
        {"tun0": TUN0_UP, "nc -zv": "nc: connect ... Connection refused\n", "curl": ""}
    )
    verdict = vpn.ready(ENV, FakeTunnel(), run)
    assert (
        not verdict.ok
        and verdict.reason
        == "192.0.2.9:3389 unreachable from the VM: nc: connect ... Connection refused"
    )
    assert not verdict.timed_out, "a refusal is an answer, so the session is alive"


def test_a_probe_that_times_out_marks_the_session_as_possibly_dead():
    timed_out = "nc: connect to 192.0.2.9 port 3389 (tcp) timed out: Operation now"
    run = runner({"tun0": TUN0_UP, "nc -zv": timed_out})
    verdict = vpn.ready(ENV, FakeTunnel(), run)
    assert not verdict.ok and verdict.timed_out
    assert len(run.calls) == 2, "silence is not an ACL denial: no second wait"


def test_tunnel_not_listening_on_mac():
    run = runner({"tun0": TUN0_UP, "nc -zv": "succeeded!"})
    verdict = vpn.ready(ENV, FakeTunnel(listening=False), run)
    assert not verdict.ok and "localhost:13389" in verdict.reason
    assert not verdict.timed_out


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
Configured as 198.51.100.99, with SSL connected and DTLS disabled"""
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


class FakeNoticePage:
    """The gateway's 'Your OS is' page, or the login form straight away."""

    def __init__(self, shows_notice):
        self.shows_notice, self.log = shows_notice, []

    def locator(self, selector, has_text=None):
        page = self

        class Located:
            first = property(lambda self: self)

            def wait_for(self):
                page.log.append("wait")

            def count(self):
                return int(page.shows_notice)

            def click(self):
                page.log.append("click continue")

        return Located()


def test_the_os_notice_is_clicked_through():
    page = FakeNoticePage(shows_notice=True)
    vpn.pass_os_notice(page)
    assert page.log == ["wait", "click continue"]


def test_a_login_form_shown_at_once_is_left_alone():
    page = FakeNoticePage(shows_notice=False)
    vpn.pass_os_notice(page)
    assert page.log == ["wait"]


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


SILENT = vpn.Verdict(
    False, "PC:3389 unreachable from the VM: timed out", timed_out=True
)
READY = vpn.Verdict(True)


class FakeVpn:
    def __init__(self, steps, up, spent=""):
        self.steps, self.up, self.spent = steps, up, spent

    def is_up(self):
        return self.up

    def has_used(self, otp):
        return otp == self.spent

    def connect(self, env, otp=""):
        self.steps.append(f"login {otp}")
        self.up = True

    def disconnect(self):
        self.steps.append("disconnect")
        self.up = False


class RecordingTunnel(FakeTunnel):
    def __init__(self, steps):
        super().__init__()
        self.steps = steps

    def open(self, target_host):
        self.steps.append("tunnel open")

    def close(self):
        self.steps.append("tunnel close")


def bring_up(vpn_up: bool, verdicts: list, otp="123456", spent="", fetch_otp=None):
    """Run bring_up() against fakes. Returns the steps taken and the exit text, if any."""
    steps = []
    verdicts = list(verdicts)
    try:
        vpn.bring_up(
            DOCTOR_ENV,
            otp,
            FakeVpn(steps, vpn_up, spent),
            RecordingTunnel(steps),
            lambda env, tunnel: verdicts.pop(0),
            fetch_otp,
        )
    except SystemExit as stop:
        return steps, str(stop)
    assert not verdicts, "bring_up() probed fewer times than expected"
    return steps, None


def test_a_working_vpn_is_reused_without_logging_in():
    assert bring_up(vpn_up=True, verdicts=[READY]) == (["tunnel open"], None)


def test_a_vpn_that_is_down_gets_one_login():
    steps, failure = bring_up(vpn_up=False, verdicts=[READY])
    assert steps == ["login 123456", "tunnel open"] and failure is None


def test_a_stale_session_is_replaced_when_there_is_an_otp(capsys):
    steps, failure = bring_up(vpn_up=True, verdicts=[SILENT, READY])
    assert failure is None
    assert steps == [
        "tunnel open",
        "tunnel close",
        "disconnect",
        "login 123456",
        "tunnel open",
    ]
    assert "reconnecting with the OTP" in capsys.readouterr().out


def test_a_stale_session_is_named_and_left_alone_without_an_otp():
    steps, failure = bring_up(vpn_up=True, verdicts=[SILENT], otp="")
    assert steps == ["tunnel open"]
    assert "up <OTP> logs in again" in failure


def fetched(code="777777"):
    """Fake fetch_otp that records each time 1Password would be asked."""

    def fetch(spent):
        fetch.asked += 1
        return code

    fetch.asked = 0
    return fetch


def test_a_vpn_that_is_down_logs_in_with_a_fetched_otp():
    fetch = fetched()
    steps, failure = bring_up(vpn_up=False, verdicts=[READY], otp="", fetch_otp=fetch)
    assert steps == ["login 777777", "tunnel open"] and failure is None


def test_a_given_otp_is_used_instead_of_a_fetched_one():
    fetch = fetched()
    steps, _ = bring_up(vpn_up=False, verdicts=[READY], fetch_otp=fetch)
    assert steps == ["login 123456", "tunnel open"] and fetch.asked == 0


def test_a_working_vpn_never_asks_for_a_fetched_otp():
    fetch = fetched()
    steps, _ = bring_up(vpn_up=True, verdicts=[READY], otp="", fetch_otp=fetch)
    assert steps == ["tunnel open"] and fetch.asked == 0


def test_a_stale_session_is_replaced_with_a_fetched_otp():
    fetch = fetched()
    steps, failure = bring_up(
        vpn_up=True, verdicts=[SILENT, READY], otp="", fetch_otp=fetch
    )
    assert failure is None and fetch.asked == 1
    assert steps[1:] == ["tunnel close", "disconnect", "login 777777", "tunnel open"]


def test_a_failed_fetch_leaves_the_session_alone():
    def no_otp(spent):
        raise SystemExit("Not connected: 1Password gave no OTP")

    steps, failure = bring_up(vpn_up=True, verdicts=[SILENT], otp="", fetch_otp=no_otp)
    assert steps == ["tunnel open"] and "1Password" in failure


class FakeOp:
    """Fake subprocess.run for `op`: answers with each queued code in turn."""

    def __init__(self, *codes, returncode=0, stderr=""):
        self.codes, self.returncode, self.stderr = list(codes), returncode, stderr
        self.commands = []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        return vpn.subprocess.CompletedProcess(
            command, self.returncode, self.codes.pop(0) + "\n", self.stderr
        )


def test_the_otp_comes_from_the_named_1password_item():
    op = FakeOp("246810")
    assert vpn.otp_from_1password("Office VPN", run=op) == "246810"
    assert op.commands == [["op", "item", "get", "Office VPN", "--otp"]]


def test_a_spent_1password_code_is_waited_out():
    naps = []
    op = FakeOp("111111", "111111", "222222")
    code = vpn.otp_from_1password(
        "Office VPN", lambda otp: otp == "111111", op, naps.append
    )
    assert code == "222222" and len(naps) == 2


def test_a_1password_error_is_reported_and_nothing_is_submitted():
    op = FakeOp("", returncode=1, stderr='"Office VPN" isn\'t an item')
    with pytest.raises(SystemExit, match="isn't an item"):
        vpn.otp_from_1password("Office VPN", run=op)


def test_a_missing_1password_cli_says_how_to_install_it():
    def no_op(command, **kwargs):
        raise FileNotFoundError("op")

    with pytest.raises(SystemExit, match="brew install 1password-cli"):
        vpn.otp_from_1password("Office VPN", run=no_op)


def test_an_acl_denial_never_costs_the_session():
    denied = vpn.Verdict(False, "F5 ACL denies PC")
    steps, failure = bring_up(vpn_up=True, verdicts=[denied])
    assert steps == ["tunnel open"]
    assert failure == "Not ready: F5 ACL denies PC"


def test_a_spent_otp_is_refused_before_the_session_is_dropped():
    steps, failure = bring_up(vpn_up=True, verdicts=[SILENT], spent="123456")
    assert steps == ["tunnel open"], "no disconnect, no login"
    assert "already submitted once" in failure


def test_a_spent_otp_is_not_submitted_to_a_vpn_that_is_down():
    steps, failure = bring_up(vpn_up=False, verdicts=[], spent="123456")
    assert steps == [] and "already submitted once" in failure


def test_a_spent_otp_is_harmless_when_no_login_is_needed():
    steps, failure = bring_up(vpn_up=True, verdicts=[READY], spent="123456")
    assert steps == ["tunnel open"] and failure is None


@pytest.mark.parametrize(
    ("vpn_up", "verdicts"),
    [(False, [SILENT]), (True, [SILENT, SILENT])],
    ids=["first login", "after a reconnect"],
)
def test_a_fresh_session_with_a_silent_pc_says_another_otp_will_not_help(
    vpn_up, verdicts
):
    steps, failure = bring_up(vpn_up, verdicts)
    assert steps.count("login 123456") == 1
    assert failure.startswith("Not ready: PC:3389 unreachable")
    assert failure.endswith("another OTP will not help")


def test_other_failures_after_a_reconnect_do_not_blame_the_pc():
    no_tunnel = vpn.Verdict(False, "nothing is listening on localhost:13389")
    steps, failure = bring_up(vpn_up=True, verdicts=[SILENT, no_tunnel])
    assert failure == "Not ready: nothing is listening on localhost:13389"


def fake_vm(monkeypatch, gone_after: int):
    """A Vpn whose openconnect is gone after that many signals, and the signals sent."""
    signals = []

    def run(command, stdin=None):
        if "pkill" in command:
            signals.append(command.split("-")[1].split()[0])
            return ""
        return "gone\n" if len(signals) >= gone_after else ""

    monkeypatch.setattr(vpn.time, "sleep", lambda s: None)
    return vpn.Vpn(run), signals


def test_disconnect_stops_at_sigint_when_openconnect_exits(monkeypatch):
    box, signals = fake_vm(monkeypatch, gone_after=1)
    box.disconnect()
    assert signals == ["INT"]


def test_disconnect_escalates_when_openconnect_hangs(monkeypatch):
    box, signals = fake_vm(monkeypatch, gone_after=3)
    box.disconnect()
    assert signals == ["INT", "TERM", "KILL"]


def test_disconnect_does_not_read_a_silent_vm_as_down(monkeypatch):
    box, _ = fake_vm(monkeypatch, gone_after=99)
    with pytest.raises(SystemExit, match="could not confirm"):
        box.disconnect()


def test_vpn_remembers_a_submitted_otp(monkeypatch, tmp_path):
    monkeypatch.setattr(vpn, "login", lambda env, otp="": "cookie")
    box = vpn.Vpn(runner({"tun0": TUN0_UP, "openconnect": ""}), tmp_path / "spent")
    assert not box.has_used("123456")
    box.connect({**DOCTOR_ENV, "VPN_PASSWORD": "secret"}, "123456")
    assert box.has_used("123456") and not box.has_used("654321")
    assert "123456" not in (tmp_path / "spent").read_text()


def test_vpn_does_not_count_an_otp_the_form_never_submitted(monkeypatch, tmp_path):
    monkeypatch.setattr(vpn, "login", lambda env, otp="": "cookie")
    box = vpn.Vpn(runner({"tun0": TUN0_UP, "openconnect": ""}), tmp_path / "spent")
    box.connect(DOCTOR_ENV, "123456")  # no VPN_PASSWORD: the window waits for it
    assert not box.has_used("123456")


def test_only_one_up_runs_at_a_time(tmp_path):
    with vpn.hold_lock(tmp_path / "lock"):
        with pytest.raises(SystemExit, match="ALREADY RUNNING"):
            vpn.hold_lock(tmp_path / "lock")
    vpn.hold_lock(tmp_path / "lock").close()  # free again once the first is done


def test_up_keeps_real_hosts_out_of_its_failure_text(monkeypatch, tmp_path):
    def fails(env, otp, box, tunnel, fetch_otp=None):
        raise SystemExit(
            "Not ready: 192.0.2.9:3389 unreachable: nc: PC.corp (192.0.2.9) refused, "
            "via sslvpn.example"
        )

    lock = tmp_path / "lock"
    monkeypatch.setattr(vpn, "load_env", lambda: {**DOCTOR_ENV, "PC_HOST": "pc.corp"})
    monkeypatch.setattr(vpn, "hold_lock", lambda: lock.open("w"))
    monkeypatch.setattr(vpn, "vm_status", lambda: "Running")
    monkeypatch.setattr(vpn, "bring_up", fails)
    with pytest.raises(SystemExit) as stop:
        vpn.up("123456")
    assert str(stop.value) == (
        "Not ready: <IP>:3389 unreachable: nc: <PC_HOST> (<IP>) refused, via <VPN_HOST>"
    )


def test_a_tunnel_that_fails_to_open_exits_without_naming_the_host(monkeypatch):
    class Failed:
        returncode = 255

    tunnel = vpn.Tunnel(13389)
    monkeypatch.setattr(tunnel, "close", lambda: None)
    monkeypatch.setattr(vpn.subprocess, "run", lambda cmd, **kw: Failed())
    with pytest.raises(SystemExit) as stop:
        tunnel.open("192.0.2.9")
    assert str(stop.value) == "Tunnel did not open: ssh exited with 255"


def test_mask_leaves_measurements_alone():
    detail = "24/40/78 ms min/avg/max, jitter 11 ms, 0% loss, MTU 1438"
    assert vpn.mask(DOCTOR_ENV, detail) == detail
