# Optional remote access

Cockpit uses systemd socket activation and binds TCP 9090 only to IPv4/IPv6
loopback, via `cockpit.socket.d/10-loopback.conf`. The server disables
firewalld for K3s compatibility; the socket binding itself prevents direct
remote access. Reach it through SSH:

```sh
ssh -L 9090:localhost:9090 your-server
```

Then open `https://localhost:9090`. Node Exporter is installed for monitoring
integrations but is not enabled or exposed by default.

Tailscale is intentionally not baked in from a third-party repository. To opt
in, follow Tailscale's current Fedora instructions, authenticate the machine,
and restrict advertised routes/SSH access to what this host actually needs.
