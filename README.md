# vpnbox - F5 VPN in a Lima VM

Connects a Mac to the office PC over remote desktop, with the F5 VPN boxed inside a Lima VM so it never touches the Mac's routes.

Private. Check company policy before using this.

Real host names and addresses live only in `.env`. This file writes `<VPN_HOST>` and `<PC_HOST>` instead.

## Setup

Once per Mac.

### 1. Install the tools

```bash
brew install lima uv
```

Also needed: Google Chrome and Windows App (Mac App Store). Python and Playwright need no install; `uv` fetches them on the first run.

### 2. Create the VM

The VM must be named `vpn`.

```bash
limactl start --name=vpn template://ubuntu
limactl shell vpn sudo apt-get update
limactl shell vpn sudo apt-get install -y openconnect
```

### 3. Fill in `.env`

```bash
cp .env.example .env
```

| Key | Value |
|---|---|
| `VPN_HOST` | Host name of the VPN login page |
| `PC_HOST` | IP address or host name of the office PC |
| `VPN_USERNAME` | Your VPN login name |
| `VPN_PASSWORD` | Optional. Leave empty to type the password in the login window each time |

### 4. Add the PC in Windows App

Add a PC with the name `localhost:13389`. Use your Windows account for the credentials.

### 5. Check

```bash
./vpnbox.py doctor
```

Before the first connect, it stops at `VPN FAIL no address on tun0`. That is expected: it means `.env` loads and the VM answers. A missing `.env` key or a stopped VM is named instead.

## Daily use

| Command | What it does |
|---|---|
| `./vpnbox.py up 123456` | Starts the VM, logs in with that OTP, connects the VPN, opens the tunnel, opens Windows App. Needs `VPN_PASSWORD` |
| `./vpnbox.py up` | The same, but you type the password and OTP in the Chrome window it opens |
| `./vpnbox.py down` | Closes the tunnel and disconnects the VPN. Ends the remote session |
| `./vpnbox.py doctor` | Measures each part of the path and changes nothing |

`up` ends with `Ready: localhost:13389`. Double-click that PC in Windows App and click Continue on the certificate warning.

## When it does not connect

- **The gateway rejects the OTP.** The Chrome window stays open. Type a new code there.
- **`Login window was closed before the login finished`.** Run `up` again with a new OTP. A code is never sent twice.
- **The session died while you were away.** Run `up` with a new OTP. It notices the dead session and logs in again.
- **`Not ready: F5 ACL denies ...`.** Check `PC_HOST` in `.env`. The PC is not off.
- **Anything else, or lag.** Run `./vpnbox.py doctor` and read the row that is not `ok`.

## How it works

1. Chrome logs in to `https://<VPN_HOST>` and the script takes the `MRHSession` cookie. openconnect cannot log in by itself, because the F5 page needs JavaScript before it shows the login form.
2. Inside the VM, `openconnect --protocol=f5` connects with that cookie. Its log is `/var/log/openconnect-vpn.log` in the VM.
3. On the Mac, `ssh -L 13389:<PC_HOST>:3389` forwards through the VM to the PC.

Terms used in the code are in `CONTEXT.md`.

## Development

```bash
uv tool install prek
prek install
prek run --all-files
```

That runs ruff and pytest, the same as CI.
