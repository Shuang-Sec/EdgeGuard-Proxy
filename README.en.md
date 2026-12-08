# EdgeGuard-Proxy

**Two proxy paths on one VPS: Hysteria 2 over UDP and VLESS behind Caddy on TCP 443.**

[![Latest release](https://img.shields.io/github/v/release/Shuang-Sec/EdgeGuard-Proxy)](https://github.com/Shuang-Sec/EdgeGuard-Proxy/releases)
[![MIT License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[中文](README.md) · English · [Quick start](#quick-start) · [Field results](#field-results) · [Documentation](#documentation)

EdgeGuard-Proxy provides configuration templates and tools for self-hosting a personal proxy. If the UDP path becomes unavailable while TCP 443 is still reachable, the client can switch to the other path on the same VPS. If both services share a single public IPv4 egress address, that address stays the same when the client switches. Use one set of parameters to generate the server configuration and profiles for Mihomo and Sing-box.

## Design and trade-offs

~~~mermaid
flowchart LR
    App["Application traffic"] --> Rules["Mihomo / Sing-box<br/>TUN + DNS + routing"]
    Rules -->|"LAN and other direct matches"| Direct["Local network"]
    Rules -->|"Proxy traffic"| Select["Client path selection"]
    subgraph VPS["One VPS"]
        Hy2["Hysteria 2"]
        Caddy["Caddy · TLS"]
        Xray["Xray · VLESS · loopback listener"]
        Exit["Public IPv4 egress"]
        Caddy -->|"WebSocket / optional XHTTP"| Xray
        Hy2 --> Exit
        Xray --> Exit
    end
    Select -->|"UDP / QUIC"| Hy2
    Select -->|"TCP 443"| Caddy
~~~

| Situation | How EdgeGuard handles it | What to expect |
| --- | --- | --- |
| UDP is unreliable | The default pair is Hysteria 2 and VLESS over WebSocket. Mihomo's `Auto-Failover` checks both paths and prefers Hysteria 2 while it is healthy. | Switching time depends on probe results and network conditions. Active connections may drop and reconnect. |
| Resolving the proxy hostname depends on the proxy itself | Clients connect to the VPS IPv4 address and still verify the TLS certificate against the hostname. Static host mappings, DNS settings, and TUN route exclusions address related routing loops. | After importing a desktop profile, apply the corresponding DNS and TUN settings as well. |
| AI and general proxy traffic need different egress policies | AI-related rules take precedence over general domestic rules. The `AI` group defaults to the primary VPS and has no `DIRECT` option. With a backup VPS configured, `PROXY` can switch between servers automatically; `AI` switches servers only when you select the backup. | A different VPS may have a different egress IP. The policy applies to traffic matched by the current rules. |

The two paths share the VPS and its upstream network. Add a separate backup VPS if you need to recover from a host outage. EdgeGuard-Proxy is intended for personal deployments; it does not include a multi-user dashboard or operate a hosted service. See the [architecture](docs/ARCHITECTURE.md), [multi-node guide](docs/MULTI_NODE.md), and [security model](docs/SECURITY.md).

## Field results

**Latest live check: December 8, 2026 (UTC+8). Hysteria 2 and VLESS-WebSocket each carried one HTTPS request that passed TLS verification and returned HTTP 200.** The requests came from isolated Mihomo instances on Windows and targeted the maintainer's own HTTPS homepage. Caddy, Hysteria 2, and Xray were running on the same ARM64 VPS with Ubuntu 24.04. The [sanitized runtime record](docs/RUNTIME_EVIDENCE.md) includes timestamps, component versions, memory readings, and reproduction steps. This check did not trigger automatic failover or establish which Git commit the deployment came from.

| Historical test | Observed result | Scope |
| --- | --- | --- |
| UDP outage drill | Switched to TCP after **12.2 s** and returned to Hysteria 2 **20.9 s** after UDP was restored. Successful egress checks returned the same IPv4 address. | One 28-second drill with Windows/Mihomo and a single VPS |
| Continuous client run | Ran for **30+ hours** and relayed **2.3 GB+** of traffic. | One observation window on the tested home connection and client |
| DNS sample | **40/40** randomized subdomain queries returned results consistent with the expected remote DNS resolution. | The client, routing, and DNS settings used for that test |

See the [benchmark report](docs/BENCHMARKS.md) and [incident notes](docs/POSTMORTEMS.md) for the test conditions and results. These measurements are specific to the environments tested. Repeat the checks if you change the network, client, or transport.

## Quick start

This guide uses **one VPS and the default WebSocket fallback**. You will need:

- An SSH-accessible VPS with a public IPv4 address, running Ubuntu 22.04/24.04 or Debian 12 on `amd64` or `arm64`.
- A hostname with an A record that resolves directly to the VPS. For the default settings, allow inbound TCP **80 / 443** and UDP **24443–25443**. If you change the UDP ports, update your cloud firewall rules to match.
- Git and Python 3 on the machine that generates the configuration (local checks used Python 3.12). The client checks also need curl. You will use SSH and SCP to copy the server files.

### 1. Generate the configuration

~~~bash
git clone --branch v3.0.0 https://github.com/Shuang-Sec/EdgeGuard-Proxy.git
cd EdgeGuard-Proxy
python3 scripts/init-wizard.py
~~~

Enter your actual IPv4 address and hostname, then select `ws`. The wizard writes the generated files to `dist/`. To configure it by hand, copy [`.env.example`](.env.example) to `.env`, set `VPS_IP` and `PROXY_DOMAIN`, and run `python3 scripts/render-configs.py --save-secrets`. Back up `.env` privately so you can reuse the same credentials when regenerating configs. Keep `.env`, `dist/`, and client QR codes out of public repositories and posts.

### 2. Deploy to the VPS

> **The commands below are for a VPS with no other Caddy sites.** The installer backs up and overwrites `/etc/caddy/Caddyfile`. If the machine already hosts sites, use a separate VPS or consult the [deployment guide](docs/DEPLOYMENT.md) to plan how to merge the generated site snippet with the shared configuration.

On the machine where you generated the configuration, replace `edgeguard-vps` with your SSH alias or login (for example, `user@example.com`):

~~~bash
ssh edgeguard-vps 'install -d -m 0700 ~/edgeguard-deploy'
scp -r dist/server scripts/install-server.sh scripts/healthcheck-server.sh edgeguard-vps:~/edgeguard-deploy/
ssh edgeguard-vps
~~~

On the VPS, check the generated files and CPU architecture with a dry run before installing:

~~~bash
cd ~/edgeguard-deploy
sudo bash install-server.sh --dist-dir ./server --dry-run
sudo bash install-server.sh --dist-dir ./server
sudo bash healthcheck-server.sh
~~~

### 3. Import a client profile and check both paths

| Client | Generated files under `dist/client/` | Setup |
| --- | --- | --- |
| Mihomo · Windows / macOS / Linux | `windows-clash-verge/`, `macos-clash-verge/`, or `linux-clash-verge/` | Import `profile.yaml` and apply the DNS and TUN settings from the same directory. Keep the default policy group selections in Rule mode. |
| Mihomo · Android / iOS and iPadOS | `android-flclash/flclash-android.yaml` or `ios-clash-mi/clashmi-ios.yaml` | Follow the mobile import steps in the [deployment guide](docs/DEPLOYMENT.md), or run `python3 scripts/lan-qr-share.py --profile android` on a trusted LAN. Use `--profile ios` for iOS or iPadOS. |
| Sing-box · Desktop / Mobile | `sing-box/desktop-tun.json` or `sing-box/mobile-tun.json` | Follow the [Sing-box guide](client/sing-box/README.md). If the CLI is available, validate the configuration first with `sing-box check -c`. |

**Transport compatibility:** Keep `ws` if you use both Mihomo and Sing-box. If you choose [XHTTP](docs/TRANSPORTS.md), compatible Mihomo clients can still use the TCP fallback. The Sing-box generator skips the XHTTP outbound for that node and keeps its Hysteria 2 outbound. Sing-box selects paths with a latency-based `urltest` group, while Mihomo's `fallback` group prefers the first healthy path in its configured order.

After importing, select each configured path in turn and visit an HTTPS IP-check site that matches the policy group you are testing. Check the selected path in the client's connection list and verify the egress IP; then restore the default policy. On Mihomo with TUN and FakeIP active, you can run the additional client checks below. Replace the example address and hostname first:

~~~bash
python3 scripts/verify-client.py --expected-vps-ip 203.0.113.10 --proxy-domain proxy.example.com --dns-rounds 20
~~~

The script contacts external test services and prints IP addresses and diagnostic results locally. Redact those details before sharing the output. Run `python3 scripts/edgeguard-dash.py --open` to open the local diagnostic dashboard. The dashboard listens only on loopback; on-demand checks send network probes.

## Operations

- **Health checks:** On a native installation, run `sudo bash scripts/healthcheck-server.sh --json`. Use `scripts/multi-node-check.py` to aggregate sanitized results from several nodes. For periodic alerts, see the optional `--with-monitoring` setup in the [monitoring guide](docs/MONITORING.md).
- **Tuning:** If the connection becomes unstable during peak hours, run `python3 scripts/tune-brutal.py --help` to review the available measurements and recommendations. Use `--apply` only when you want to update your local `.env`.
- **Upgrades and rollback:** Record the Git tag and component versions, and keep private backups of `.env` and the active Caddy configuration. Render and dry-run the new version, then check the services and both paths after deployment. To roll back, restore the previous configuration and any binaries you changed. The Git tag pins the project templates and scripts; the installer can still resolve current upstream releases when it installs missing binaries.

## Documentation

| What you want to do | Start here |
| --- | --- |
| Install from scratch, import a profile, or adjust DNS/TUN | [Native installation](docs/DEPLOYMENT.md) · [Sing-box client guide](client/sing-box/README.md) |
| Choose a transport, automate deployment, or add a second VPS | [WS vs. XHTTP](docs/TRANSPORTS.md) · [Docker Compose](deploy/docker/README.md) · [Ansible](deploy/ansible/README.md) · [Primary and backup nodes](docs/MULTI_NODE.md) |
| Check service health, set up alerts, or resolve a problem | [Health checks and optional alerts](docs/MONITORING.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) |
| Reuse the routing rules | [Standalone rule sets](rulesets/README.md). Configure DNS and TUN for your client separately. |
| Understand the design, evidence, and limitations | [Architecture](docs/ARCHITECTURE.md) · [Latest runtime record](docs/RUNTIME_EVIDENCE.md) · [Historical benchmarks](docs/BENCHMARKS.md) · [Incident notes](docs/POSTMORTEMS.md) |
| Report a problem or contribute | [Contributing](CONTRIBUTING.md) · [Publication privacy checklist](docs/PRIVACY_CHECKLIST.md) · [Changelog](CHANGELOG.md) |

## Local validation

After changing templates or documentation, you can generate example configurations and run these checks locally. They do not connect to your VPS or read deployment logs. Install PyYAML for the unit tests in a Python virtual environment; the commands below use Bash on Linux/macOS.

~~~bash
python3 -m venv .tmp-venv
source .tmp-venv/bin/activate
python3 -m pip install PyYAML
python3 scripts/render-configs.py --example-check --output-dir .tmp-check-ws
python3 scripts/render-configs.py --example-check --fallback-transport xhttp --output-dir .tmp-check-xhttp
python3 -m unittest discover -s tests -v
python3 scripts/audit-sanitization.py --check-git-history
~~~

[MIT License](LICENSE) © 2026 [Shuang-Sec](https://github.com/Shuang-Sec)
