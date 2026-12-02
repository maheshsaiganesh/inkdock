# Wireless: the Kindle over Tailscale

Away from the cable (on a charger in another room, on campus or café Wi-Fi), the Kindle can reach your computer through
[Tailscale](https://tailscale.com). Every device only makes outbound connections, traffic is WireGuard end to end, and it works on
networks that isolate clients. Inside the tunnel nothing changes: the same `GET /frame.png`, the same token, and the same pinned
certificate as on the cable.

**Status:** run on a Paperwhite 3 with a Mac as the host (it started by itself on a wall charger, signed in, and pictures arrived).
Not yet run with a Windows PC as the wireless host, or for days at a time.

**The Kindle still has to join the Wi-Fi itself.** Kindles generally cannot join WPA2-Enterprise networks (university login Wi-Fi).
Use a network with an ordinary password: home Wi-Fi, a phone hotspot, or a campus "devices" network. Don't type a university
password into a jailbroken device anyway.

## How it runs
```
 Kindle (LINK=tailnet)                                         your Mac / PC
   tailscaled --tun=userspace-networking (only while the        `serve --wired` also listens on its tailnet address
   wireless dashboard runs; no kernel module, no open ports)    (100.x.y.z), and nowhere else on the Wi-Fi
   curl through its SOCKS port ── WireGuard ──────────────────►  /frame.png  (same token, same pinned certificate)
```
The Kindle picks the wireless profile by itself when it is docked on a charger with **no computer on the cable**. A computer on
the cable always wins.

## One-time setup
1. **Tailscale on your computer(s)**, signed in and switched on (`tailscale status` shows the addresses).
2. **An access rule** (admin console → Access controls) so the Kindle can reach only the dashboard port:
   ```json
   "tagOwners": { "tag:kindle": ["autogroup:admin"] },
   "grants": [ { "src": ["tag:kindle"], "dst": ["autogroup:member"], "ip": ["tcp:8443"] } ]
   ```
   Nothing should list `tag:kindle` as a destination. If your policy still has the default allow-all rule, replace it, or the tag
   restricts nothing.
3. **An auth key** (admin console → Settings → Keys): single use, not ephemeral, tagged `tag:kindle`, pre-approved. Save it as
   `secrets/tailscale-authkey`. (Without one the Kindle shows a `login.tailscale.com/...` address on its screen the first time: open it on a
   signed-in computer, then tag the device in the console.)
4. In `config.toml` on each computer:
   ```toml
   [tailnet]
   enabled = true
   ```
   and restart the server / watcher.
5. **Windows only, elevated:** `scripts\tailnet-firewall.ps1` (allows TCP 8443 on this PC's tailnet address from 100.64.0.0/10 only).
6. Build and copy (Kindle as a drive: *Menu → USB drive*):
   ```sh
   python -m inkdock bundle tailnet --out dist                     # downloads Tailscale's static ARM build, checksum verified
   python -m inkdock bundle auto --auto-wifi tailnet --out dist
   ```
   Copy `dist/inkdock/tailnet.conf`, `tailnet.hdr`, `tailnet.pem`, the `ts/` folder (~60 MB), plus `inkdock.sh`, `menu.layout`,
   `menu.sum` and `menu/` to the Kindle's `inkdock/`, and **add** the line `AUTO_WIFI=tailnet` to the Kindle's existing `auto.conf`
   (don't replace the file). On a Mac, `sh scripts/deploy-kindle.sh` does exactly this and checks every file.
7. Plug the Kindle into a wall charger with Wi-Fi. Within a couple of minutes `inkdock.log` shows `starting 'tailnet'`,
   `tailscale: connected` and pictures arrive.

The computer does not need to run the server all day. The USB watcher holds the tailnet port, and the Kindle's first connection
starts the server, which stops again after 15 idle minutes.

## If it does not work
Read `inkdock/inkdock.log` (*Menu → USB drive*):

| Log line | Meaning |
|---|---|
| `tailscale: the daemon did not start` | Older Kindle kernels may need an older client: `python -m inkdock bundle tailnet --ts-version 1.80.3` |
| `tailscale: sign this Kindle in at https://login.tailscale.com/...` | No usable auth key: open the address on a signed-in computer, or put a fresh key in `inkdock/ts/authkey` |
| `tailscale: could not connect` | No internet, a captive portal, or the key was rejected (expired / already used) |
| `fetch ... rc=7` / `rc=28` on every host | Tunnel up, no computer answered: Tailscale off, `[tailnet] enabled` missing, watcher not running, Windows firewall, or the access rule |
| `fetch ... rc=60` | Certificate mismatch: `tailnet.pem` must be the same file as `wired.pem` |
| `fetch ... rc=22` | Token mismatch: `tailnet.hdr` must equal `wired.hdr` |

## Security notes
* The Kindle's Tailscale identity is stored on its USB storage, readable by any computer it is plugged into. The access rule limits a
  stolen identity to port 8443, which still needs the token and only returns pictures. Remove the device in the admin console if the Kindle is lost.
* The auth key is single use and deleted from the Kindle after sign-in.
* The daemon runs only while the wireless dashboard is up, in `--shields-up` userspace mode with log upload off.
