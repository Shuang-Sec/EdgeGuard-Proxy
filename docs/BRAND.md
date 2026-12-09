# EdgeGuard-Proxy：品牌与发布文案

**项目定位：** 一台 VPS，两条通道，运行状态有据可查。EdgeGuard-Proxy 是 Shuang-Sec 维护的个人开源项目，提供双通道自托管代理的配置生成器、部署工具与运行记录。

| 素材 | 用法 |
| --- | --- |
| [项目标识](assets/edgeguard-mark.svg) | 项目图标、小尺寸署名 |
| [README 横幅](assets/edgeguard-banner.svg) | GitHub 两个语言版本的 README 首屏 |
| [分享图 PNG](assets/edgeguard-social.png) · [矢量源](assets/edgeguard-social.svg) | GitHub 社交预览与发布卡片，1280×640 |

深蓝是底色，冷蓝和青绿分别代表两条传输路径；汇合点表示它们部署在同一台 VPS。对外截图使用示例环境或脱敏后的实测页。

## GitHub About

> 一台 VPS 上的自托管双通道代理，带配置生成、部署巡检和可复核的运行记录。

> Self-hosted dual-transport proxy stack for one VPS, with deployment tooling and documented field checks.

建议 Topics：`self-hosted`、`personal-proxy`、`hysteria2`、`caddy`、`xray`、`mihomo`、`sing-box`、`failover`。

## 可直接分享

> 我把自己维护的 EdgeGuard-Proxy 开源了：用一台 VPS 运行 Hysteria 2 和 VLESS-WebSocket，两种传输各有适用场景。仓库有配置向导、双语快速开始和可复核的运行记录。如果你也在维护个人代理，可以从快速开始读起，再按自己的网络条件复验。
>
> [EdgeGuard-Proxy · GitHub](https://github.com/Shuang-Sec/EdgeGuard-Proxy)

> I maintain EdgeGuard-Proxy, a personal open-source toolkit for running Hysteria 2 and VLESS over WebSocket on one VPS. The repo includes configuration tooling, deployment guides, and field checks with the conditions under which they ran.
>
> [EdgeGuard-Proxy · GitHub](https://github.com/Shuang-Sec/EdgeGuard-Proxy)

## 本轮发布文案草稿

以下是候选版素材。公开分享时应附上[当前发布状态](RELEASE_STATUS.md)：锁定的官方服务端组件有待修复的上游依赖问题，不能宣传为生产升级推荐。

> **EdgeGuard-Proxy：给一台 VPS 的两条通道，也给每次升级一条回退路径。** 这次把裸机安装依赖锁到了具体版本，加入共享 Caddy 的预检、受管文件快照和独立恢复命令。12 月 8 日的现场抽样中，Hysteria 2 为 20/20，VLESS-WebSocket 为 19/20；另一次五轮切换都成功回到了主通道。仓库列出了那次超时、每轮耗时和复核方法。[实测](RUNTIME_EVIDENCE.md) · [安装与回退](INSTALL_VALIDATION.md) · [迁移](DEPLOYMENT.md#升级与回退)

正式发布时再填写真实标签。品牌图不写测速或可用率承诺；发布说明链接到[变更日志](../CHANGELOG.md)。引用实测时一起给出日期、环境和样本量；同机两条通道共享宿主机，切换到另一台 VPS 也可能改变出口地址。
