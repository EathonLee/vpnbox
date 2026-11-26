# vpnbox - F5 VPN in a Lima VM

Daily commands for connecting to the office PC with the VPN boxed inside a Lima VM instead of running on the Mac.

Private. Check company policy before using this.

Why the tunnel works and how to debug it is written up separately as a lab in the networking repo. This file is only the procedure.

## Placeholders

Real values are not written here.

| Placeholder | Meaning |
|---|---|
| `<VPN_HOST>` | Host name of the VPN login page |
| `<PC_HOST>` | IP address or host name of the office PC |

## Connect

The order matters.

### 1. Start the VM

```bash
limactl start vpn
```

- `limactl start` — boots a stopped VM. Harmless if it is already running.
- `vpn` — the VM name.

### 2. Log in with the browser and copy the cookie

1. Open `https://<VPN_HOST>` in a browser on the Mac and log in.
2. When the browser asks to open the F5 VPN client, cancel. Letting it open rewrites the Mac's routes.
3. Open developer tools (Chrome: `Cmd+Option+I`).
4. Go to Application → Cookies → `https://<VPN_HOST>`.
5. Copy the Value of the row named `MRHSession`.

Copy it fresh every time. An old value does not work.

### 3. Connect the VPN inside the VM (window A)

```bash
limactl shell vpn
```

- `limactl shell` — opens a shell inside the VM.

```bash
sudo openconnect --protocol=f5 --cookie="MRHSession=<value>" https://<VPN_HOST>
```

- `sudo` — creating a network interface and changing routes needs root.
- `--protocol=f5` — use the F5 protocol. The default is Cisco AnyConnect.
- `--cookie="MRHSession=<value>"` — skip the login step and present the session the browser already obtained.
- `https://<VPN_HOST>` — the VPN server.

Connected when the output stops at this line. Keep the window open.

```
Using vhost-net for tun acceleration, ring size 32
```

### 4. Open the SSH tunnel on the Mac (window B)

```bash
command ssh -F ~/.lima/vpn/ssh.config -o ControlMaster=no -o ControlPath=none lima-vpn -N -L 13389:<PC_HOST>:3389
```

- `command` — run the real `ssh` program, skipping the terminal's wrapper.
- `-F ~/.lima/vpn/ssh.config` — use the SSH config file Lima generated for this VM.
- `-o ControlMaster=no` — do not act as the master of a shared connection.
- `-o ControlPath=none` — do not reuse an existing shared connection.
- `lima-vpn` — the host alias for this VM in that config file.
- `-N` — only set up the tunnel. No remote shell.
- `-L 13389:<PC_HOST>:3389` — Mac port 13389 is forwarded by the VM to port 3389 on the office PC.

No output and no prompt is the expected result. Keep the window open.

### 5. Windows App

Double-click the PC named `localhost:13389`. Click Continue on the certificate warning.

## Disconnect

1. Disconnect in Windows App.
2. `Ctrl+C` in window B.
3. `Ctrl+C` in window A.
4. Log out of the VPN page in the browser.
5. Optional: `limactl stop vpn`.

## If the connection drops

- Screen gone, window A still on its last line: redo steps 4 and 5.
- Window A back at a shell prompt: the VPN dropped. Start again from step 2.

## Quick checks

`./vpnbox.py up` runs all of these before printing `Ready`. If it prints `Not ready: F5 ACL denies ...`, check `PC_HOST` in `.env` first.

`./vpnbox.py up 123456` fills in the OTP and submits the login for you, so there is nothing to type in the Chrome window. It needs `VPN_PASSWORD` in `.env`; without it the window waits for the password. If the gateway rejects the code, the window stays open for a new one. If the VPN is already up but a 3-second probe of the PC times out, the session is treated as dead: `up` disconnects and logs in again with that code. Without a code it only reports this and leaves the VPN alone. A code that was already submitted once is never sent again, and only one `up` runs at a time.

`./vpnbox.py doctor` measures the same path at any time and changes nothing: latency to the gateway and to the PC, whether the VPN runs over UDP or fell back to TCP, the gateway's idle timeout, and the checks below. Run it when the session is laggy or will not connect.

| Where | Command | Good result |
|---|---|---|
| VM | `ip addr show tun0` | An `inet` line, with `UP,LOWER_UP` in the flags |
| VM | `nc -zv <PC_HOST> 3389` | `succeeded` |
| Mac | `nc -zv localhost 13389` | `succeeded` |

## F5-specific notes

### Why openconnect cannot log in by itself

- Tried: `sudo openconnect --protocol=f5 https://<VPN_HOST>`
- Got: `Unknown form ID 'hidden_form' (expected 'auth_form')`
- Cause: the server sends a page called `hidden_form` before the login form. A browser submits it with JavaScript. openconnect does not run JavaScript, so it never reaches the login form.
- Fix: log in with a browser and pass the `MRHSession` cookie. That is step 2.

### The connected state looks like a hang

openconnect stops at `Using vhost-net for tun acceleration, ring size 32` and does not return to the prompt. That is the connected state, not an error.
