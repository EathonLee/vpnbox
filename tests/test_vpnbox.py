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
