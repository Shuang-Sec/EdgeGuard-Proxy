"""线路工具共用的输入校验与临时 Mihomo 生命周期。"""
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

import yaml


LOOPBACK = "127.0.0.1"
NODE_PAIRS = {
    # 移动端固定端口条目仍在主 VPS，和备用 VPS 不是一回事。
    "primary": (("Primary-Hysteria2", "Primary-Hy2-PortHop"), ("Fallback-VLESS-TCP443",)),
    "backup": (("Backup-Node-Hysteria2",), ("Backup-Node-VLESS-TCP443",)),
}


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def target_url(raw):
    try:
        url = urlsplit(raw)
        if (url.scheme != "https" or not url.hostname or url.username is not None or
                url.password is not None or url.fragment or url.port == 0 or
                any(c.isspace() or ord(c) < 32 for c in raw)):
            raise ValueError
    except ValueError:
        raise ValueError("目标必须是无用户信息或片段的 HTTPS URL。") from None
    return url


def read_profile(path):
    with path.open("rb") as stream:
        payload = stream.read(2 * 1024 * 1024 + 1)
    if len(payload) > 2 * 1024 * 1024:
        raise ValueError("客户端配置超过 2 MiB；请提供生成器的单份配置。")
    return yaml.safe_load(payload)


def select_tunnels(profile, node):
    proxies = profile.get("proxies") if isinstance(profile, dict) else None
    if not isinstance(proxies, list) or not all(isinstance(p, dict) for p in proxies):
        raise ValueError("需要 EdgeGuard 直接生成、内含 proxies 的 Mihomo YAML。")
    selected = []
    for aliases, kind in zip(NODE_PAIRS[node], ("hysteria2", "vless")):
        matches = [p for p in proxies if p.get("name") in aliases]
        if len(matches) != 1 or matches[0].get("type") != kind:
            raise ValueError("选中的节点缺少唯一的 Hysteria 2 / VLESS 后备通道。")
        spec = matches[0]
        if spec.get("skip-cert-verify", False) is not False or spec.get("dialer-proxy"):
            raise ValueError("线路采样要求验证 TLS 且不经额外的中转节点。")
        selected.append(deepcopy(spec))
    udp, tcp = selected
    if (not isinstance(udp.get("server"), str) or not udp["server"] or
            udp["server"] != tcp.get("server")):
        raise ValueError("配置中的两条通道没有指向同一服务器。")
    transport = tcp.get("network")
    if tcp.get("tls") is not True or transport not in ("ws", "xhttp"):
        raise ValueError("需要启用 TLS 的 WebSocket 或 XHTTP 后备通道。")
    return selected, transport


@contextmanager
def isolated_mihomo(mihomo, names, build):
    """为配置工厂分配独立回环地址，结束时关闭核心并移除含凭据的临时文件。"""
    with tempfile.TemporaryDirectory(prefix="edgeguard-line-") as tmp:
        config = Path(tmp) / "line.yaml"
        with ExitStack() as sockets:
            ports = {}
            for key in names:
                sock = sockets.enter_context(socket.socket())
                sock.bind((LOOPBACK, 0))
                ports[key] = sock.getsockname()[1]
            payload, meta = build(ports)
            fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as writer:
                yaml.safe_dump(payload, writer, sort_keys=False)
        core = subprocess.Popen([mihomo, "-d", tmp, "-f", str(config)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            until = time.monotonic() + 8
            pending = set(ports.values())
            while pending and core.poll() is None and time.monotonic() < until:
                for port in tuple(pending):
                    try:
                        with socket.create_connection((LOOPBACK, port), timeout=0.15):
                            pending.remove(port)
                    except OSError:
                        pass
                if pending:
                    time.sleep(0.05)
            if pending or core.poll() is not None:
                raise RuntimeError("临时 Mihomo 未能启动回环入口；检查核心版本和所选配置。")
            yield ports, meta, core
        finally:
            if core.poll() is None:
                core.terminate()
                try:
                    core.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    core.kill()
                    core.wait()
