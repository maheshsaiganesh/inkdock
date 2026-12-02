# Security

## The model in one paragraph
The Kindle never listens: it opens **no** inbound port and starts no daemon (except Tailscale's userspace client, and only while a
wireless dashboard runs). It makes outbound HTTPS requests to one URL, trusts exactly **one** certificate (your computer's
self-signed one, pinned; a missing pin aborts), sends a bearer token from a file (never on a command line), refuses redirects and
plain HTTP, caps the download size, and paints a response only if it starts with the PNG signature. Its config is parsed with a
whitelist, never `source`d, and it writes only under `/mnt/us/inkdock` and `/tmp`. The stock UI comes back on exit, on unplug, and from
an EXIT trap; a reboot always restores the stock Kindle.

## On your computer
* **Frame server:** one route, `GET /frame.png`, with a constant-time token check and a per-address lockout after 10 bad tries.
  Everything else is a bare 404. TLS 1.2+. It binds to loopback by default, to the cable address `192.168.15.200` while the
  Kindle is on the cable, and (if enabled) to your Tailscale address. It refuses a non-loopback plain-HTTP bind.
* **Control panel:** `127.0.0.1` only, a per-install login cookie (`secrets/gui-token`, mode 0600), a custom header on every write
  (blocks cross-site requests), and a Host-header check. Its Kindle-file area can view or edit only the four profile files, and it
  never exposes secrets, Tailscale state or arbitrary paths.
* **Firewall:** the Windows script adds one rule scoped to `192.168.15.244 → 192.168.15.200:8443`. Optional lockdown scripts
  (`scripts/mac-lockdown.sh`, `scripts/wired-lockdown.ps1`) restrict the cable to that port, in case other programs listen on all
  interfaces.
* **Claude view:** the permission hook only answers when you tap Allow / Deny on the Kindle, and never on its own. Hook files are
  readable by your user only.
* **Secrets:** `config.toml`, `secrets/` (token, certificate key, feed URLs, Tailscale key), `logs/` and `dist/` are git-ignored.
  `python scripts/privacy_check.py --staged` checks a commit for tokens, keys, home paths, emails, private IPs and coordinates.

## Things to know
* Anyone holding the Kindle can read its storage (it is a USB drive): that includes the token and the pinned certificate (not its
  key). The token only gets pictures, and only from the cable address or your tailnet. If a Kindle is lost, run
  `python -m inkdock token --force` and rebuild the bundle.
* KOReader ships an SSH plugin. It is off by default; never turn it on on a shared network.

## Reporting a vulnerability
Please use GitHub's **private vulnerability reporting** (*Security → Report a vulnerability*) rather than a public issue.
