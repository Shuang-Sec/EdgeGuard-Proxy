import importlib.util
import ipaddress
import json
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


render_mod = load_module("render_configs_inv", "scripts/render-configs.py")

CRITICAL_AI_AND_ANTIFRAUD_RULES = [
    "DOMAIN-SUFFIX,claude.ai,AI",
    "DOMAIN-SUFFIX,claudeusercontent.com,AI",
    "DOMAIN-SUFFIX,anthropic.com,AI",
    "DOMAIN-SUFFIX,chatgpt.com,AI",
    "DOMAIN-SUFFIX,openai.com,AI",
    "DOMAIN-SUFFIX,challenges.cloudflare.com,AI",
    "DOMAIN-SUFFIX,recaptcha.net,AI",
    "DOMAIN-SUFFIX,hcaptcha.com,AI",
    "DOMAIN-SUFFIX,sift.com,AI",
    "DOMAIN-SUFFIX,datadoghq.com,AI",
    "DOMAIN-SUFFIX,statsig.com,AI",
    "DOMAIN-SUFFIX,stripe.com,AI",
]

REQUIRED_PRIVATE_CIDRS = [
    "127.0.0.0/8",
    "::1/128",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "100.64.0.0/10",
    "fc00::/7",
    "fe80::/10",
]


class TestSecurityInvariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.out_ws = Path(cls._tmp.name) / "dist-ws"
        cls.out_xhttp = Path(cls._tmp.name) / "dist-xhttp"
        render_mod.render_all(render_mod.example_values("ws"), cls.out_ws, with_cn_games=True, is_example=True)
        render_mod.render_all(
            render_mod.example_values("xhttp", "stream-one"), cls.out_xhttp, with_cn_games=True, is_example=True
        )

        cls.all_profiles = {
            "windows-ws": yaml.safe_load((cls.out_ws / "client/windows-clash-verge/profile.yaml").read_text(encoding="utf-8")),
            "macos-ws": yaml.safe_load((cls.out_ws / "client/macos-clash-verge/profile.yaml").read_text(encoding="utf-8")),
            "linux-ws": yaml.safe_load((cls.out_ws / "client/linux-clash-verge/profile.yaml").read_text(encoding="utf-8")),
            "android-ws": yaml.safe_load((cls.out_ws / "client/android-flclash/flclash-android.yaml").read_text(encoding="utf-8")),
            "ios-ws": yaml.safe_load((cls.out_ws / "client/ios-clash-mi/clashmi-ios.yaml").read_text(encoding="utf-8")),
            "windows-xhttp": yaml.safe_load((cls.out_xhttp / "client/windows-clash-verge/profile.yaml").read_text(encoding="utf-8")),
            "macos-xhttp": yaml.safe_load((cls.out_xhttp / "client/macos-clash-verge/profile.yaml").read_text(encoding="utf-8")),
            "linux-xhttp": yaml.safe_load((cls.out_xhttp / "client/linux-clash-verge/profile.yaml").read_text(encoding="utf-8")),
            "android-xhttp": yaml.safe_load((cls.out_xhttp / "client/android-flclash/flclash-android.yaml").read_text(encoding="utf-8")),
            "ios-xhttp": yaml.safe_load((cls.out_xhttp / "client/ios-clash-mi/clashmi-ios.yaml").read_text(encoding="utf-8")),
        }

        cls.all_dns = {
            "windows": yaml.safe_load((cls.out_ws / "client/windows-clash-verge/dns_config.yaml").read_text(encoding="utf-8"))["dns"],
            "macos": yaml.safe_load((cls.out_ws / "client/macos-clash-verge/dns_config.yaml").read_text(encoding="utf-8"))["dns"],
            "linux": yaml.safe_load((cls.out_ws / "client/linux-clash-verge/dns_config.yaml").read_text(encoding="utf-8"))["dns"],
            "android": cls.all_profiles["android-ws"]["dns"],
            "ios": cls.all_profiles["ios-ws"]["dns"],
        }

        cls.hy2_srv = yaml.safe_load((cls.out_ws / "server/hysteria2/server.yaml").read_text(encoding="utf-8"))
        cls.xray_ws = json.loads((cls.out_ws / "server/xray/config.json").read_text(encoding="utf-8"))
        cls.xray_xhttp = json.loads((cls.out_xhttp / "server/xray/config.json").read_text(encoding="utf-8"))
        cls.caddy_ws = (cls.out_ws / "server/caddy/Caddyfile").read_text(encoding="utf-8")
        cls.caddy_snip_ws = (cls.out_ws / "server/caddy/edgeguard-site-snippet.caddy").read_text(encoding="utf-8")
        cls.caddy_xhttp = (cls.out_xhttp / "server/caddy/Caddyfile").read_text(encoding="utf-8")
        cls.caddy_snip_xhttp = (cls.out_xhttp / "server/caddy/edgeguard-site-snippet.caddy").read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_pure_ip_endpoints_and_strict_tls_verification_all_platforms(self):
        for label, doc in self.all_profiles.items():
            for proxy in doc["proxies"]:
                ip = ipaddress.ip_address(proxy["server"])
                self.assertEqual(ip.version, 4, f"{label} proxy {proxy['name']} must use pure IPv4 to prevent DNS deadlock")
                self.assertIs(proxy["skip-cert-verify"], False, f"{label} proxy {proxy['name']} must enforce TLS verification")
                sni = proxy.get("sni") or proxy.get("servername")
                self.assertEqual(sni, "proxy.example.com", f"{label} proxy {proxy['name']} missing SNI")

    def test_ai_group_never_allows_direct_all_platforms(self):
        for label, doc in self.all_profiles.items():
            groups = {g["name"]: g for g in doc["proxy-groups"]}
            self.assertIn("Auto-Failover", groups, f"{label} missing Auto-Failover fallback group")
            self.assertEqual(groups["Auto-Failover"]["type"], "fallback")
            self.assertNotIn("DIRECT", groups["AI"]["proxies"], f"{label} AI group must NEVER contain DIRECT")

    def test_desktop_8_layer_rule_ordering_and_no_resolve(self):
        desktop_cases = [
            ("windows-ws", "PROCESS-NAME,Weixin.exe,DIRECT", "PROCESS-NAME,DeltaForceClient-Win64-Shipping.exe,DIRECT"),
            ("macos-ws", "PROCESS-NAME,WeChat,DIRECT", "GEOSITE,apple-cn,DIRECT"),
            ("linux-ws", "PROCESS-NAME,wechat,DIRECT", "PROCESS-NAME,linuxqq,DIRECT"),
        ]
        for label, domestic_anchor_a, domestic_anchor_b in desktop_cases:
            rules = self.all_profiles[label]["rules"]
            idx_a = rules.index(domestic_anchor_a)
            idx_b = rules.index(domestic_anchor_b)
            idx_stun = rules.index("DST-PORT,3478,PROXY")
            idx_cn_site = rules.index("GEOSITE,cn,DIRECT")
            idx_cn_ip = rules.index("GEOIP,CN,DIRECT,no-resolve")

            for rule in CRITICAL_AI_AND_ANTIFRAUD_RULES:
                self.assertIn(rule, rules, f"{label} missing critical AI/anti-fraud rule: {rule}")
                r_idx = rules.index(rule)
                self.assertLess(r_idx, idx_a, f"{label}: {rule} must precede domestic process/app rules")
                self.assertLess(r_idx, idx_cn_site, f"{label}: {rule} must precede GEOSITE,cn")

            # Domestic apps must sit BELOW AI and ABOVE STUN lock
            self.assertLess(idx_a, idx_stun, label)
            self.assertLess(idx_b, idx_stun, label)
            # GEOIP,CN without no-resolve must NEVER exist
            self.assertNotIn("GEOIP,CN,DIRECT", rules, label)
            self.assertLess(idx_cn_site, idx_cn_ip, label)
            self.assertEqual(rules[-1], "MATCH,PROXY", label)

    def test_mobile_mrs_rule_ordering_and_no_resolve(self):
        mobile_cases = [
            ("ios-ws", "RULE-SET,apple-cn,DIRECT"),
            ("android-ws", "PROCESS-NAME,com.tencent.mm,DIRECT"),
        ]
        for label, domestic_anchor in mobile_cases:
            rules = self.all_profiles[label]["rules"]
            idx_dom = rules.index(domestic_anchor)
            idx_stun = rules.index("DST-PORT,3478,PROXY")
            idx_cn_site = rules.index("RULE-SET,cn-domain,DIRECT")
            idx_cn_ip = rules.index("RULE-SET,cn-ip,DIRECT,no-resolve")
            for rule in CRITICAL_AI_AND_ANTIFRAUD_RULES:
                self.assertIn(rule, rules, f"{label} missing critical AI/anti-fraud rule: {rule}")
                self.assertLess(rules.index(rule), idx_dom, f"{label}: {rule} must precede domestic rules")
                self.assertLess(rules.index(rule), idx_cn_site, f"{label}: {rule} must precede cn-domain")
            self.assertLess(idx_dom, idx_stun, label)
            self.assertNotIn("RULE-SET,cn-ip,DIRECT", rules, label)
            self.assertLess(idx_cn_site, idx_cn_ip, label)
            self.assertEqual(rules[-1], "MATCH,PROXY", label)

    def test_dns_anti_deadlock_and_ipv6_disabled_all_platforms(self):
        for label, dns_block in self.all_dns.items():
            self.assertIs(dns_block["ipv6"], False, f"{label} DNS must disable IPv6")
            self.assertIs(dns_block["respect-rules"], True, f"{label} DNS must set respect-rules: true")
            self.assertIs(dns_block["use-hosts"], True, f"{label} DNS must enable static hosts")
            for ns in dns_block["proxy-server-nameserver"] + dns_block["direct-nameserver"]:
                self.assertIn(
                    ns,
                    ("https://223.5.5.5/dns-query", "https://1.12.12.12/dns-query"),
                    f"{label} bootstrap/direct DoH must use IP-literal endpoints, got {ns}",
                )

    def test_server_dual_protocol_ipv4_and_acl_parity_ws_and_xhttp(self):
        # Hysteria 2 IPv4-only outbound & ACL
        hy2_ob = self.hy2_srv["outbounds"][0]
        self.assertEqual(hy2_ob["direct"]["mode"], 4)
        hy2_acl = "\n".join(self.hy2_srv["acl"]["inline"])
        for cidr in REQUIRED_PRIVATE_CIDRS:
            self.assertIn(f"reject({cidr})", hy2_acl)

        # Both WS and XHTTP Xray configs enforce loopback inbound, access=none, UseIPv4 & full private ACL
        for label, xray_srv in [("ws", self.xray_ws), ("xhttp", self.xray_xhttp)]:
            inb = xray_srv["inbounds"][0]
            self.assertEqual(inb["listen"], "127.0.0.1", label)
            self.assertEqual(xray_srv["log"]["access"], "none", label)
            xray_ob = xray_srv["outbounds"][0]
            self.assertEqual(xray_ob["streamSettings"]["sockopt"]["domainStrategy"], "UseIPv4", label)
            blocked_ips = set(xray_srv["routing"]["rules"][1]["ip"])
            for cidr in REQUIRED_PRIVATE_CIDRS:
                self.assertIn(cidr, blocked_ips, f"{label} missing blocked CIDR {cidr}")

    def test_caddy_anti_probe_and_xff_stripping_ws_and_xhttp(self):
        for label, txt in [("Caddyfile-ws", self.caddy_ws), ("snippet-ws", self.caddy_snip_ws)]:
            self.assertIn("header Upgrade websocket", txt, f"{label} must gate WS path on Upgrade header")
            self.assertIn("header_up -X-Forwarded-For", txt, f"{label} must strip X-Forwarded-For before Xray")

        for label, txt in [("Caddyfile-xhttp", self.caddy_xhttp), ("snippet-xhttp", self.caddy_snip_xhttp)]:
            self.assertIn("reverse_proxy h2c://127.0.0.1:", txt, f"{label} must proxy XHTTP via h2c")
            self.assertIn("method POST", txt, f"{label} stream-one must gate on POST so plain GET gets 404")
            self.assertIn("header_up -X-Forwarded-For", txt, f"{label} must strip X-Forwarded-For before Xray")

    def test_ops_scripts_restart_all_services_and_avoid_curl_double_zero_bug(self):
        install_sh = (ROOT / "scripts/install-server.sh").read_text(encoding="utf-8")
        # Re-running installer to switch WS <-> XHTTP or rotate secrets must restart xray-fallback & firewall
        self.assertRegex(install_sh, r"systemctl restart[^\n]*xray-fallback")
        self.assertRegex(install_sh, r"systemctl restart[^\n]*hysteria2-firewall")
        self.assertRegex(install_sh, r"systemctl restart[^\n]*caddy")
        self.assertRegex(install_sh, r"systemctl restart[^\n]*hysteria2\b")

        health_sh = (ROOT / "scripts/healthcheck-server.sh").read_text(encoding="utf-8")
        # `curl -w '%{http_code}' ... || echo 000` prints '000000' on connection failure; must never recur
        self.assertNotIn("|| echo 000", health_sh)


if __name__ == "__main__":
    unittest.main()
