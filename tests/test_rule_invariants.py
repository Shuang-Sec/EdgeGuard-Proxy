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
        cls.out = Path(cls._tmp.name) / "dist"
        render_mod.render_all(render_mod.example_values(), cls.out, with_cn_games=True, is_example=True)
        cls.win_prof = yaml.safe_load((cls.out / "client/windows-clash-verge/profile.yaml").read_text(encoding="utf-8"))
        cls.win_dns = yaml.safe_load((cls.out / "client/windows-clash-verge/dns_config.yaml").read_text(encoding="utf-8"))
        cls.ios_prof = yaml.safe_load((cls.out / "client/ios-clash-mi/clashmi-ios.yaml").read_text(encoding="utf-8"))
        cls.hy2_srv = yaml.safe_load((cls.out / "server/hysteria2/server.yaml").read_text(encoding="utf-8"))
        cls.xray_srv = json.loads((cls.out / "server/xray/config.json").read_text(encoding="utf-8"))
        cls.caddyfile = (cls.out / "server/caddy/Caddyfile").read_text(encoding="utf-8")
        cls.caddy_snip = (cls.out / "server/caddy/edgeguard-site-snippet.caddy").read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_pure_ip_endpoints_and_strict_tls_verification(self):
        for label, doc in [("windows", self.win_prof), ("ios", self.ios_prof)]:
            for proxy in doc["proxies"]:
                ip = ipaddress.ip_address(proxy["server"])
                self.assertEqual(ip.version, 4, f"{label} proxy {proxy['name']} must use pure IPv4 to prevent DNS deadlock")
                self.assertIs(proxy["skip-cert-verify"], False, f"{label} proxy {proxy['name']} must enforce TLS verification")
                sni = proxy.get("sni") or proxy.get("servername")
                self.assertEqual(sni, "proxy.example.com", f"{label} proxy {proxy['name']} missing SNI")

    def test_ai_group_never_allows_direct(self):
        for label, doc in [("windows", self.win_prof), ("ios", self.ios_prof)]:
            groups = {g["name"]: g for g in doc["proxy-groups"]}
            self.assertIn("Auto-Failover", groups, f"{label} missing Auto-Failover fallback group")
            self.assertEqual(groups["Auto-Failover"]["type"], "fallback")
            self.assertNotIn("DIRECT", groups["AI"]["proxies"], f"{label} AI group must NEVER contain DIRECT")

    def test_windows_8_layer_rule_ordering_and_no_resolve(self):
        rules = self.win_prof["rules"]
        idx_weixin = rules.index("PROCESS-NAME,Weixin.exe,DIRECT")
        idx_game = rules.index("PROCESS-NAME,DeltaForceClient-Win64-Shipping.exe,DIRECT")
        idx_stun = rules.index("DST-PORT,3478,PROXY")
        idx_cn_site = rules.index("GEOSITE,cn,DIRECT")
        idx_cn_ip = rules.index("GEOIP,CN,DIRECT,no-resolve")

        for rule in CRITICAL_AI_AND_ANTIFRAUD_RULES:
            self.assertIn(rule, rules, f"Missing critical AI/anti-fraud rule: {rule}")
            r_idx = rules.index(rule)
            self.assertLess(r_idx, idx_weixin, f"{rule} must precede domestic process rules")
            self.assertLess(r_idx, idx_cn_site, f"{rule} must precede GEOSITE,cn")

        # Domestic apps & games must sit BELOW AI and ABOVE STUN lock
        self.assertLess(idx_weixin, idx_stun)
        self.assertLess(idx_game, idx_stun)
        # GEOIP,CN without no-resolve must NEVER exist
        self.assertNotIn("GEOIP,CN,DIRECT", rules)
        self.assertLess(idx_cn_site, idx_cn_ip)
        self.assertEqual(rules[-1], "MATCH,PROXY")

    def test_ios_rule_ordering_and_no_resolve(self):
        rules = self.ios_prof["rules"]
        idx_cn_site = rules.index("RULE-SET,cn-domain,DIRECT")
        idx_cn_ip = rules.index("RULE-SET,cn-ip,DIRECT,no-resolve")
        for rule in CRITICAL_AI_AND_ANTIFRAUD_RULES:
            self.assertIn(rule, rules, f"iOS missing critical AI/anti-fraud rule: {rule}")
            self.assertLess(rules.index(rule), idx_cn_site)
        self.assertNotIn("RULE-SET,cn-ip,DIRECT", rules)
        self.assertLess(idx_cn_site, idx_cn_ip)
        self.assertEqual(rules[-1], "MATCH,PROXY")

    def test_dns_anti_deadlock_and_ipv6_disabled(self):
        for label, dns_block in [("windows", self.win_dns["dns"]), ("ios", self.ios_prof["dns"])]:
            self.assertIs(dns_block["ipv6"], False, f"{label} DNS must disable IPv6")
            self.assertIs(dns_block["respect-rules"], True, f"{label} DNS must set respect-rules: true")
            self.assertIs(dns_block["use-hosts"], True, f"{label} DNS must enable static hosts")
            for ns in dns_block["proxy-server-nameserver"] + dns_block["direct-nameserver"]:
                self.assertIn(ns, ("https://223.5.5.5/dns-query", "https://1.12.12.12/dns-query"),
                              f"{label} bootstrap/direct DoH must use IP-literal endpoints, got {ns}")

    def test_server_dual_protocol_ipv4_and_acl_parity(self):
        # Hysteria 2 IPv4-only outbound & ACL
        hy2_ob = self.hy2_srv["outbounds"][0]
        self.assertEqual(hy2_ob["direct"]["mode"], 4)
        hy2_acl = "\n".join(self.hy2_srv["acl"]["inline"])
        for cidr in REQUIRED_PRIVATE_CIDRS:
            self.assertIn(f"reject({cidr})", hy2_acl)

        # Xray loopback-only inbound, IPv4-only outbound & ACL parity
        inb = self.xray_srv["inbounds"][0]
        self.assertEqual(inb["listen"], "127.0.0.1")
        self.assertEqual(self.xray_srv["log"]["access"], "none")
        xray_ob = self.xray_srv["outbounds"][0]
        self.assertEqual(xray_ob["streamSettings"]["sockopt"]["domainStrategy"], "UseIPv4")
        blocked_ips = set(self.xray_srv["routing"]["rules"][1]["ip"])
        for cidr in REQUIRED_PRIVATE_CIDRS:
            self.assertIn(cidr, blocked_ips)

    def test_caddy_anti_probe_and_xff_stripping(self):
        for label, txt in [("Caddyfile", self.caddyfile), ("snippet", self.caddy_snip)]:
            self.assertIn("header Upgrade websocket", txt, f"{label} must gate WS path on Upgrade header")
            self.assertIn("header_up -X-Forwarded-For", txt, f"{label} must strip X-Forwarded-For before Xray")


if __name__ == "__main__":
    unittest.main()
