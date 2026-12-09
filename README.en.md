<h1 align="center">
  <img src="docs/assets/edgeguard-banner.svg" alt="EdgeGuard-Proxy — Shuang-Sec" width="100%" />
</h1>

<p align="center"><strong>One VPS. Two transports. A self-hosted proxy you can verify and maintain.</strong></p>
<p align="center">Hysteria 2 over UDP and VLESS-WebSocket over TCP 443.<br />Generate server, Mihomo, and sing-box configurations from the same inputs.</p>
<p align="center">
  <a href="#quick-start"><strong>Quick start</strong></a> ·
  <a href="#field-results">Field results</a> ·
  <a href="#documentation">Docs</a> ·
  <a href="README.md">简体中文</a>
</p>
<p align="center">
  <a href="https://github.com/Shuang-Sec/EdgeGuard-Proxy/releases/tag/v3.0.0">v3.0.0 release notes</a> ·
  <a href="LICENSE">MIT license</a> ·
  <a href="https://github.com/Shuang-Sec">Shuang-Sec</a>
</p>

## Who this is for

If you maintain a VPS and want TCP available on the same machine when UDP stops working, EdgeGuard-Proxy gives you tools to generate configurations, deploy, and check both paths. I built it while maintaining my own node. The [field results](#field-results) include test conditions and failures so you can judge how they apply to your setup.

- **Two transports on one host.** The default Mihomo fallback group selects the first healthy entry in order. Both transports keep the same egress address when they share a single public IPv4 egress. Existing connections may need to reconnect.
- **One configuration, multiple clients.** The wizard generates server, Mihomo, and sing-box configurations. Apply the documented DNS and TUN settings on desktop, and use the default WebSocket transport if you mix client cores.
- **Tools for routine checks.** Run the server health check, use the local diagnostics dashboard, or follow the [troubleshooting guide](docs/TROUBLESHOOTING.md). A VPS or upstream network failure requires a separate backup node.

[See how the two paths fit together →](docs/ARCHITECTURE.md)

**Already running a node and seeing slowdowns?** Run the [three-path comparison](docs/LINE_DIAGNOSTICS.md) on the device that sees the problem: direct, pinned UDP, and pinned TCP. If UDP still works but is repeatedly slower, consider [latency-based selection](docs/DEPLOYMENT.md#晚高峰按时延切换). Both features are in the development candidate and can be checked without updating the VPS.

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
> The steps below use published `v3.0.0`. Its installer backs up and replaces `/etc/caddy/Caddyfile`. On a host with other Caddy sites, merge the site snippet as described in the tagged guide. Check the [upstream releases](docs/UPSTREAM_STATUS.md) before installing or upgrading, and see the [release status](docs/RELEASE_STATUS.md) for the development candidate.

1. **Generate.** Run `python3 scripts/init-wizard.py` from the checkout above. Enter your IPv4 and domain and choose `ws`. Output goes to `dist/`. Back up `.env` privately and keep `.env`, `dist/`, and client QR codes out of public shares.
2. **Deploy.** Follow the [v3.0.0 bare-metal guide](https://github.com/Shuang-Sec/EdgeGuard-Proxy/blob/v3.0.0/docs/DEPLOYMENT.md) to copy `dist/server/`, the installer, and the health check. Run `sudo bash install-server.sh --dist-dir ./server --dry-run` first, then follow the guide to install and run `sudo bash healthcheck-server.sh`. The Git tag pins repository scripts and templates. The released installer resolves upstream versions for missing components.
3. **Import and verify.** Choose a profile from `dist/client/`. On desktop Mihomo, import the matching `profile.yaml` and apply its DNS/TUN overrides. For mobile, see the [deployment guide](docs/DEPLOYMENT.md); for sing-box, see the [client guide](client/sing-box/README.md). Select each path in turn, make an HTTPS request that matches the proxy rule, and check the client’s connection log before restoring the default policy.

## Field results

**December 9, 2026 at 18:19 (UTC+08:00): the maintainer upgraded the components on the ARM64 VPS.** The site and client settings stayed in place. Direct, Hysteria 2, and VLESS-WebSocket each passed **6/6** HTTPS checks both before and after the upgrade. The maintainer's build includes dependency fixes; see the [release status](docs/RELEASE_STATUS.md) for the public installer.

From the same Windows / Mihomo test point, all three paths passed **20/20** HTTPS/TLS checks in the morning and **6/6** in the final morning repeat. The 72-hour Caddy log reviewed that morning included **29,331** WebSocket upgrades, **12** responses with status `499`, and no site `5xx` entries.

**18:43 (UTC+08:00): a separate Caddy logging SDK fix followed.** The maintainer deployed `v2.11.9-edgeguard.2` with the logging module at `v1.48.0`, which fixes [GHSA-q7gw-24fr-5p69](https://github.com/advisories/GHSA-q7gw-24fr-5p69). See the [production retest](docs/RUNTIME_EVIDENCE.md) for the deployed build.

| Experiment | Observation |
| --- | --- |
| Brief UDP interruption · December 8 | In **5/5** rounds, new requests switched to TCP and switched back to UDP on recovery. Median time to the first success: **25.38 s** out, **13.84 s** back. |
| UDP still reachable, but slower · December 9 | With added delay, full request medians were **1.827 s** over UDP and **1.100 s** over TCP. The default ordered policy stayed on UDP; an isolated latency-based policy selected TCP, then returned to UDP when the delay was removed. That policy was an experimental candidate. |
| Per-request route evidence · December 9 | An [isolated rehearsal](docs/FAILOVER_REHEARSAL.md) used Mihomo connection records to confirm **UDP → TCP → UDP** under both policies. For ordered failover, the first TCP success took **20.63 s** after the cut; the first UDP success took **6.69 s** after restore. |

[Read test conditions, versions, and verification steps →](docs/RUNTIME_EVIDENCE.md) · [Historical benchmarks](docs/BENCHMARKS.md)

These observations apply to the tested site, client, and windows. WebSocket upgrade counts do not measure the entire tunnel lifetime. The switch tests cover new requests; long-lived connection continuity was not tested. The 18:19 check verified the new binaries and their checksums; the existing site configuration stayed in place.

## Documentation

| I want to… | Start here |
| --- | --- |
| Deploy and import profiles | [Bare metal / existing Caddy](docs/DEPLOYMENT.md) · [sing-box](client/sing-box/README.md) · [Docker Compose](deploy/docker/README.md) · [Ansible](deploy/ansible/README.md) |
| Choose a transport or add a VPS | [WebSocket and XHTTP](docs/TRANSPORTS.md) · [Primary and backup nodes](docs/MULTI_NODE.md) · [Standalone rulesets](rulesets/README.md) |
| Inspect, monitor, or troubleshoot | [Three-path comparison](docs/LINE_DIAGNOSTICS.md) · [Failover rehearsal](docs/FAILOVER_REHEARSAL.md) · [Health checks and alerts](docs/MONITORING.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Postmortems](docs/POSTMORTEMS.md) |
| Understand limits and versions | [Architecture](docs/ARCHITECTURE.md) · [Security boundaries](docs/SECURITY.md) · [Candidate release status](docs/RELEASE_STATUS.md) · [Local validation](docs/LOCAL_VALIDATION.md) · [Changelog](CHANGELOG.md) |
| Report a problem or contribute | [Contributing](CONTRIBUTING.md) · [Sanitization checklist](docs/PRIVACY_CHECKLIST.md) · [Brand and sharing](docs/BRAND.md) |

If you find the project useful, consider starring it. When [reporting a problem](https://github.com/Shuang-Sec/EdgeGuard-Proxy/issues/new/choose), include your client version, the symptom, and sanitized steps to reproduce it.

[MIT License](LICENSE) · [Shuang-Sec](https://github.com/Shuang-Sec)
