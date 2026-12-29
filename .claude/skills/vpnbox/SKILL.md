---
name: vpnbox
description: Connect, disconnect or diagnose the office-PC remote desktop behind the boxed F5 VPN. Use when the user wants to start or stop remote work, or says the Windows App session is laggy or will not connect.
---

# vpnbox

Terms are in `CONTEXT.md`. Real host names and addresses live only in `.env`: write `<VPN_HOST>` and `<PC_HOST>` in anything you say or save.

## Connect

Launcher result, from before you read this: !`.claude/skills/vpnbox/start.sh '$ARGUMENTS'`

- **`STARTED`**: `up` ran with the OTP, typed or from 1Password. For one from 1Password, the user must approve the Touch ID prompt. Do not run it again. Report the last line, usually `Ready: localhost:13389` or `Not ready: <reason>`; any other last line is the failure, so report it as it is, with `<PC_HOST>` in place of any address that is still in it.
- **Last line `STILL WAITING`**: first tell the user to look at the Chrome window, and to type a fresh OTP there if it shows a rejection. Then run `.claude/skills/vpnbox/start.sh wait` and report its last line.
- **`ALREADY RUNNING`**, anywhere in the output: an earlier `up` is still going and this OTP was not used. Tell the user to type it in the Chrome window that is already open.
- **"already submitted once"**: the same OTP came twice and was not sent again. Ask for a new one.
- **`NOT STARTED`, and the user wants to connect**: run `./vpnbox.py up` in the background. If `.env` has `VPN_OTP_ITEM`, 1Password supplies the OTP and the user only approves Touch ID; otherwise tell the user to type the OTP in the Chrome window it opens.
- **"1Password gave no OTP"**, or `op` is not installed: report the line and ask for a typed OTP instead.
- **An OTP typed in a plain message**: invoke this skill with the digits as its arguments, so the launcher uses them at once.

A rejected login leaves the Chrome window waiting with no timeout. Tell the user to type a fresh OTP there; a second automatic attempt risks locking the account.

## Disconnect or reconnect

`./vpnbox.py down`, and any restart of the VPN, ends the user's remote session. Ask first.

## Diagnose

Run `./vpnbox.py doctor`. It changes nothing. Report the rows and what they mean, then recommend; leave the fixing to the user's say-so.

| Row | Reading |
|---|---|
| `VPN` or `Path` is `FAIL` | That part is down; `up` rebuilds it. A down VPN needs a new OTP, typed or from 1Password. |
| `VPN` is `ok` but `Path` timed out | The session may be dead behind a live `tun0`. `up` with a new OTP probes once (3 s), then logs in again by itself; without an OTP, and without `VPN_OTP_ITEM`, it only says so. Seen 2026-11-26, when the PC was on all along. If `up` says "another OTP will not help", the session is fresh and the PC itself is silent: stop asking for OTPs. |
| `Path` says "F5 ACL denies" | Wrong `PC_HOST`, or the account's ACL changed. The PC is not off. |
| `VPN transport` is `SLOW` | Expected here, see below. |
| `VM -> PC` much worse than `Mac -> gateway` | The tunnel adds the trouble. If both are equally bad, it is the internet path. |
| `Idle timeout` | A session that died while the user was away is this, not a fault. |

## Known facts

Checked 2026-11-25. Recheck with `doctor` before relying on them much later.

**Lag.** DTLS does not come up, so the VPN is TLS over TCP and RDP runs TCP-in-TCP; `ssh -L` also keeps RDP off its UDP transport. Whether the gateway does not offer DTLS or UDP is blocked is unknown; openconnect `-v` on the next connect would show. MTU, the ssh hop, openconnect CPU and Wi-Fi measured fine.

What helps is in Windows App → edit the PC:

- Display: Retina optimisation off, about 1920×1080, one monitor, 16-bit colour.
- Devices & Audio: Printers and Smart cards off if unused, Play sound Never.

**Limits set by the company.** State them as limits; IT is the way to change them.

- Only port 3389 reaches the PC. The F5 ACL refuses 22, 5985/5986, 445, 135 and 443, and port 80 answers with the gateway's denial page. So nothing inside the PC can be run or read from the Mac.
- Clipboard fails in both directions with Windows App set to Bidirectional. Text and files do not move between the Mac and the PC.
- The remote desktop is not visible to Claude. Work inside the PC is the user's.
