<h1 align="center">
  <img src="docs/assets/edgeguard-banner.svg" alt="EdgeGuard-Proxy — Shuang-Sec" width="100%" />
</h1>

<p align="center"><strong>One VPS. Two transports. A self-hosted proxy you can verify and maintain.</strong></p>
<p align="center">Hysteria 2 over UDP and VLESS-WebSocket over TCP 443.<br />Generate server, Mihomo, and sing-box configurations from the same inputs.</p>
<p align="center">
  <a href="#quick-start"><strong>Quick start</strong></a> ·
  <a href="#field-results">Field results</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="README.md">简体中文</a>
</p>
<p align="center">
  <a href="https://github.com/Shuang-Sec/EdgeGuard-Proxy/releases/tag/v3.0.0">v3.0.0 release notes</a> ·
  <a href="LICENSE">MIT license</a> ·
  <a href="https://github.com/Shuang-Sec">Maintained by Shuang-Sec</a>
</p>

## Who this is for

If you maintain a VPS and want TCP available on the same machine when UDP stops working, EdgeGuard-Proxy gives you tools to generate configurations, deploy, and check both paths. I built it while maintaining my own node. The [field results](#field-results) include test conditions and failures so you can judge how they apply to your setup.

- **Two transports on one host.** The default Mihomo fallback group selects the first healthy entry in order. Both transports keep the same egress address when they share a single public IPv4 egress. Existing connections may need to reconnect.
- **One configuration, multiple clients.** The wizard generates server, Mihomo, and sing-box configurations. Apply the documented DNS and TUN settings on desktop, and use the default WebSocket transport if you mix client cores.
- **Tools for routine checks.** Run the server health check, use the local diagnostics dashboard, or follow the [troubleshooting guide](docs/TROUBLESHOOTING.md). A VPS or upstream network failure requires a separate backup node.

[See how the two paths fit together →](docs/ARCHITECTURE.md)

## Quick start

### Preview locally without a VPS

You need Git and Python 3. These commands generate example files so you can inspect the server and client layouts.

~~~bash
git clone --branch v3.0.0 https://github.com/Shuang-Sec/EdgeGuard-Proxy.git
cd EdgeGuard-Proxy
python3 scripts/render-configs.py --example-check --output-dir .tmp-edgeguard-preview
~~~

Look in `.tmp-edgeguard-preview/server/` and `.tmp-edgeguard-preview/client/`. The examples are for inspection; they cannot connect to a live node.

### Deploy to your own VPS

Use Ubuntu 22.04/24.04 or Debian 12 (`amd64` / `arm64`) with a public IPv4. Point the domain’s A record directly at the VPS and allow inbound TCP **80 / 443** and UDP **24443–25443** for the default setup.

> [!IMPORTANT]
> Check the [upstream release status](docs/UPSTREAM_STATUS.md) before a new installation or upgrade. The installer backs up and replaces `/etc/caddy/Caddyfile`. If you already run Caddy sites, follow the [shared Caddy instructions](docs/DEPLOYMENT.md#已有-caddy-站点).

1. **Generate.** Run `python3 scripts/init-wizard.py` from the checkout above. Enter your IPv4 and domain and choose `ws`. Output goes to `dist/`. Back up `.env` privately and keep `.env`, `dist/`, and client QR codes out of public shares.
2. **Deploy.** Follow the [bare-metal guide](docs/DEPLOYMENT.md) to copy `dist/server/`, the installer, and the health check. Run `sudo bash install-server.sh --dist-dir ./server --dry-run` first, then follow the guide to install and run `sudo bash healthcheck-server.sh`. The Git tag pins this repository’s scripts and templates. The released installer resolves upstream versions for missing components.
3. **Import and verify.** Choose a profile from `dist/client/`. On desktop Mihomo, import the matching `profile.yaml` and apply its DNS/TUN overrides. For mobile, see the [deployment guide](docs/DEPLOYMENT.md); for sing-box, see the [client guide](client/sing-box/README.md). Select each path in turn, make an HTTPS request that matches the proxy rule, and check the client’s connection log before restoring the default policy.

## Field results

**Latest sample: December 9, 2026 (UTC+08:00), from one Windows / Mihomo test point to one ARM64 VPS.** Hysteria 2, VLESS-WebSocket, and the direct path each passed **20/20** HTTPS/TLS checks, then **6/6** in the final repeat. The site’s 72-hour Caddy log included **29,331** WebSocket upgrades, **12** responses with status `499`, and no site `5xx` entries.

| Experiment | Observation |
| --- | --- |
| Brief UDP interruption · December 8 | In **5/5** rounds, new requests switched to TCP and switched back to UDP on recovery. Median time to the first success: **25.38 s** out, **13.84 s** back. |
| UDP still reachable, but slower · December 9 | With added delay, full request medians were **1.827 s** over UDP and **1.100 s** over TCP. The default ordered policy stayed on UDP; an isolated latency-based policy selected TCP, then returned to UDP when the delay was removed. That policy was an experimental candidate. |

[Read test conditions, versions, and verification steps →](docs/RUNTIME_EVIDENCE.md) · [Historical benchmarks](docs/BENCHMARKS.md)

These observations apply to the tested site, client, and windows. Upgrade counts do not measure the entire tunnel lifetime. The switch tests cover new requests; long-lived connection continuity was not tested. The live configuration could not be traced to an exact Git commit.

## Documentation

| I want to… | Start here |
| --- | --- |
| Deploy and import profiles | [Bare metal / existing Caddy](docs/DEPLOYMENT.md) · [sing-box](client/sing-box/README.md) · [Docker Compose](deploy/docker/README.md) · [Ansible](deploy/ansible/README.md) |
| Choose a transport or add a VPS | [WebSocket and XHTTP](docs/TRANSPORTS.md) · [Primary and backup nodes](docs/MULTI_NODE.md) · [Standalone rulesets](rulesets/README.md) |
| Inspect, monitor, or troubleshoot | [Health checks and alerts](docs/MONITORING.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Postmortems](docs/POSTMORTEMS.md) |
| Understand limits and versions | [Architecture](docs/ARCHITECTURE.md) · [Security boundaries](docs/SECURITY.md) · [Upstream releases](docs/UPSTREAM_STATUS.md) · [Changelog](CHANGELOG.md) |
| Report a problem or contribute | [Contributing](CONTRIBUTING.md) · [Sanitization checklist](docs/PRIVACY_CHECKLIST.md) · [Brand and sharing](docs/BRAND.md) |

If you find the project useful, consider starring it. When [reporting a problem](https://github.com/Shuang-Sec/EdgeGuard-Proxy/issues/new/choose), include your client version, the symptom, and sanitized steps to reproduce it.

[MIT License](LICENSE) · [Shuang-Sec](https://github.com/Shuang-Sec)
