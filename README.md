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
| `VPN_OTP_ITEM` | Optional. Name of the 1Password item that holds the VPN one-time password. See below |

#### Let 1Password supply the OTP

This works only if you have the QR code that set up the authenticator. A phone authenticator cannot hand its code to the Mac.

1. In the 1Password app, edit an item, choose add more → one-time password, and scan that QR code. Check that it shows the same code as the phone. The scan reads the screen: keep the QR code visible beside 1Password, and allow 1Password under System Settings → Privacy & Security → Screen & System Audio Recording.
2. `brew install 1password-cli`, then turn on Settings → Developer → Integrate with 1Password CLI.
3. `op item get "<item name>" --otp` must print the code.
4. Put the item name in `VPN_OTP_ITEM`. Set `VPN_PASSWORD` too, or the login window still waits for you to type the password.

This keeps both login factors on one Mac. Check that your company allows it.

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
| `./vpnbox.py up` | The same, but you type the password and OTP in the Chrome window it opens. With `VPN_OTP_ITEM` set, 1Password asks for Touch ID and supplies the OTP, but only when a login is needed |
| `./vpnbox.py down` | Closes the tunnel and disconnects the VPN. Ends the remote session |
| `./vpnbox.py doctor` | Measures each part of the path and changes nothing |

`up` ends with `Ready: localhost:13389`. Double-click that PC in Windows App and click Continue on the certificate warning.

## When it does not connect

- **The gateway rejects the OTP.** The Chrome window stays open. Type a new code there.
- **`1Password gave no OTP`.** Run `op item get "<item name>" --otp` and fix what it reports. `up 123456` still works meanwhile.
- **`Login window was closed before the login finished`.** Run `up` again with a new OTP. A code is never sent twice.
- **The session died while you were away.** Run `up` with a new OTP, or plain `up` when `VPN_OTP_ITEM` is set. It notices the dead session and logs in again.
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
