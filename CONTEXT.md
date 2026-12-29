# Domain language

| Term | Meaning |
|---|---|
| **VPN** | The openconnect session inside the Lima VM. Up when `tun0` has an address. The `Vpn` class: `connect()` is the whole login, and it remembers a submitted OTP so it is never sent twice. |
| **Tunnel** | The ssh port forward from the Mac to the office PC through the VM. Identified by its local port, never by its target. `Tunnel.open()` always replaces any previous forward on that port. |
| **Ready** | The whole path works: VPN up, the VM can reach `PC_HOST:3389`, and the tunnel is listening on the Mac. Checked by `ready()`, which returns a **Verdict**. |
| **Verdict** | `ok` plus a one-line `reason` naming which part of the path failed. `timed_out` is set when the VPN is up but the PC gave no answer at all. |
| **Stale session** | A VPN whose `tun0` still has an address but which no longer carries traffic. Only a new login revives it. `bring_up()` judges it from a reused VPN and one timed-out probe, and replaces it only when there is an OTP for the new login: one given on the command line, or one 1Password can supply (`VPN_OTP_ITEM`). |
| **ACL denial** | The F5 gateway refusing a destination. Seen as instant `Connection refused` from the VM and an HTTP 302 to `my.acl.php3`. Means a wrong `PC_HOST` or a policy problem, not a down PC. |
| **Check** | One row of `doctor`: a part of the path, a status (`ok`, `info`, `SLOW`, `WARN`, `FAIL`) and a one-line detail. `doctor` only reports; the **Ready** verdict is its last row. |
