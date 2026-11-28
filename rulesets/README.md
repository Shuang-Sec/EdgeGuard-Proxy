# EdgeGuard-Proxy 独立可复用规则集（Standalone Rulesets）

即使你尚未部署 EdgeGuard-Proxy 的全套双协议服务端，也可以直接将本目录下的规则集以 `rule-providers` 形式引入你现有的 **Clash Verge Rev / Mihomo / FlClash / Clash Mi** 配置，快速获得同等强度的 **AI 零泄露、风控/指纹/支付防混流、WebRTC STUN 锁死**能力。

---

## 规则集清单

| 文件 | `behavior` | `format` | 推荐绑定策略组 | 作用说明 |
| :--- | :--- | :--- | :--- | :--- |
| [`ai-core.yaml`](ai-core.yaml) | `domain` | `yaml` | `AI`（禁止含 `DIRECT`） | 主流 AI 平台核心域（Claude / ChatGPT / Gemini / Grok / Cursor / Perplexity / Copilot 等 22 域） |
| [`ai-antifraud.yaml`](ai-antifraud.yaml) | `domain` | `yaml` | `AI`（禁止含 `DIRECT`） | 第三方验证码 / 风控指纹 / 遥测 / 鉴权 / Stripe 支付 / IP 检测域（55 域），杜绝主站走代理而风控 SDK 走直连 |
| [`ai-zero-leak-classical.yaml`](ai-zero-leak-classical.yaml) | `classical` | `yaml` | `AI`（禁止含 `DIRECT`） | 上述 `ai-core` + `ai-antifraud` 的单文件合集（77 条 `DOMAIN-SUFFIX`），适合精简配置 |
| [`webrtc-stun-lock.yaml`](webrtc-stun-lock.yaml) | `classical` | `yaml` | `PROXY` | 锁死浏览器 WebRTC / STUN / TURN 探测端口（`3478`、`5349`、`19302`、`19305-19309`）与 `stun` 关键词 |
| [`cn-games-direct.yaml`](cn-games-direct.yaml) | `classical` | `yaml` | `DIRECT` | （可选，Windows）国产大型游戏、WeGame、腾讯 ACE 反作弊、网易 UU 远程与虎牙直连规则 |

---

## 直接订阅示例（Clash Verge Rev / Mihomo / FlClash / Clash Mi）

将以下片段合并到你的现有配置中：

```yaml
rule-providers:
  edgeguard-ai-core:
    type: http
    behavior: domain
    format: yaml
    interval: 86400
    proxy: PROXY
    url: https://raw.githubusercontent.com/Shuang-Sec/EdgeGuard-Proxy/main/rulesets/ai-core.yaml
    path: ./ruleset/edgeguard-ai-core.yaml

  edgeguard-ai-antifraud:
    type: http
    behavior: domain
    format: yaml
    interval: 86400
    proxy: PROXY
    url: https://raw.githubusercontent.com/Shuang-Sec/EdgeGuard-Proxy/main/rulesets/ai-antifraud.yaml
    path: ./ruleset/edgeguard-ai-antifraud.yaml

  edgeguard-webrtc-lock:
    type: http
    behavior: classical
    format: yaml
    interval: 86400
    proxy: PROXY
    url: https://raw.githubusercontent.com/Shuang-Sec/EdgeGuard-Proxy/main/rulesets/webrtc-stun-lock.yaml
    path: ./ruleset/edgeguard-webrtc-lock.yaml

  # 可选：Windows 国内游戏/反作弊直连
  edgeguard-cn-games:
    type: http
    behavior: classical
    format: yaml
    interval: 86400
    proxy: PROXY
    url: https://raw.githubusercontent.com/Shuang-Sec/EdgeGuard-Proxy/main/rulesets/cn-games-direct.yaml
    path: ./ruleset/edgeguard-cn-games.yaml

rules:
  # 1. 私有局域网与自有服务器直连（放在最顶层）
  - GEOSITE,private,DIRECT
  - GEOIP,private,DIRECT,no-resolve

  # 2. AI 核心与第三方风控/指纹/支付域（必须置顶于一切国内规则与进程规则之前！）
  - RULE-SET,edgeguard-ai-core,AI
  - RULE-SET,edgeguard-ai-antifraud,AI

  # 3. 国内微信/QQ/可选国内游戏直连（放在 AI 之下、WebRTC 之上，保证国内语音打洞直连）
  # - RULE-SET,edgeguard-cn-games,DIRECT

  # 4. WebRTC / STUN / TURN 防泄露锁死
  - RULE-SET,edgeguard-webrtc-lock,PROXY

  # 5. 其他海外/国内分流（切记 GEOIP,CN 必须带 no-resolve，末尾保留 MATCH,PROXY）
  - GEOSITE,cn,DIRECT
  - GEOIP,CN,DIRECT,no-resolve
  - MATCH,PROXY
```

> **关键安全提醒**：
> 1. 你的 `AI` 策略组内**绝对不要包含 `DIRECT`**，避免误选或故障切换时回落到本地真实 IP。
> 2. `edgeguard-ai-core` 与 `edgeguard-ai-antifraud` 必须位于 `GEOSITE,cn` 及一切国内进程规则**之前**。
> 3. 务必将 `GEOIP,CN,DIRECT` 修正为 `GEOIP,CN,DIRECT,no-resolve`，并关闭客户端与 DNS 中的 `ipv6: false`。
