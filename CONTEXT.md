# Domain language

| Term | Meaning |
|---|---|
| **VPN** | The openconnect session inside the Lima VM. Up when `tun0` has an address. |
| **Tunnel** | The ssh port forward from the Mac to the office PC through the VM. Identified by its local port, never by its target. `Tunnel.open()` always replaces any previous forward on that port. |
| **Ready** | The whole path works: VPN up, the VM can reach `PC_HOST:3389`, and the tunnel is listening on the Mac. Checked by `ready()`, which returns a **Verdict**. |
| **Verdict** | `ok` plus a one-line `reason` naming which part of the path failed. |
| **ACL denial** | The F5 gateway refusing a destination. Seen as instant `Connection refused` from the VM and an HTTP 302 to `my.acl.php3`. Means a wrong `PC_HOST` or a policy problem, not a down PC. |
| **Check** | One row of `doctor`: a part of the path, a status (`ok`, `info`, `SLOW`, `WARN`, `FAIL`) and a one-line detail. `doctor` only reports; the **Ready** verdict is its last row. |
