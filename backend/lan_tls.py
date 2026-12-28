"""LAN IP detection, local Root CA / TLS certificate provisioning, and pure-SVG QR codes.

All certificate artifacts stay inside the caller-provided portable `cert_dir`
(typically `./data/certs/`) with zero writes to the system drive and zero external services.
"""

from __future__ import annotations

import datetime
import ipaddress
import re
import socket
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, Union

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

try:
    import qrcode
    import qrcode.constants
    import qrcode.image.svg
except ImportError:  # pragma: no cover - surfaced clearly if qrcode not installed
    qrcode = None  # type: ignore[assignment]


_PRIVATE_LAN_NETWORKS = (
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
)

# Virtual / container / tunnel / VPN interface keywords (lowercased)
_VIRTUAL_ADAPTER_KEYWORDS = (
    "vethernet",
    "wsl",
    "hyper-v",
    "docker",
    "vmware",
    "vmnet",
    "virtualbox",
    "vbox",
    "virbr",
    "loopback",
    "tailscale",
    "zerotier",
    "wireguard",
    "wintun",
    "tap-windows",
    "tap ",
    "tun ",
    "tun0",
    "utun",
    "vpn",
    "clash",
    "mihomo",
    "sing-box",
    "meta",
    "radmin",
    "hamachi",
    "npcap",
    "teredo",
    "isatap",
    "bluetooth",
    "蓝牙",
    "虚拟",
    "本地连接*",
    "local area connection*",
)

# Real physical LAN / Wi-Fi adapter keywords (lowercased)
_PHYSICAL_ADAPTER_KEYWORDS = (
    "wi-fi",
    "wifi",
    "wlan",
    "wireless",
    "无线局域网",
    "无线网络",
    "ethernet",
    "以太网",
    "en0",
    "eth0",
    "wlp",
    "enp",
)

# Common host-only / container subnets that should lose to real LAN IPs
_VIRTUAL_SUBNETS = (
    ipaddress.IPv4Network("192.168.56.0/24"),   # VirtualBox Host-Only
    ipaddress.IPv4Network("192.168.122.0/24"),  # libvirt default
    ipaddress.IPv4Network("172.17.0.0/16"),     # Docker bridge default
    ipaddress.IPv4Network("198.18.0.0/15"),     # Clash/Mihomo fake-ip / benchmarking
    ipaddress.IPv4Network("100.64.0.0/10"),     # CGNAT / Tailscale
)

_IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")

CA_VALIDITY_DAYS = 3650
SERVER_VALIDITY_DAYS = 365  # <= 398 days required by Apple iOS/macOS TLS policy
CERT_RENEW_THRESHOLD_DAYS = 30


@dataclass(frozen=True)
class NetworkCandidate:
    ip: str
    adapter: str = ""
    has_gateway: bool = False


def is_private_lan_ipv4(ip_str: str) -> bool:
    """Return True if `ip_str` is an RFC 1918 private LAN IPv4 address."""
    try:
        addr = ipaddress.IPv4Address(ip_str.strip())
    except ValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return False
    return any(addr in net for net in _PRIVATE_LAN_NETWORKS)


def _is_virtual_adapter_name(adapter: str) -> bool:
    low = adapter.lower()
    return any(keyword in low for keyword in _VIRTUAL_ADAPTER_KEYWORDS)


def _is_physical_adapter_name(adapter: str) -> bool:
    low = adapter.lower()
    if _is_virtual_adapter_name(low):
        return False
    return any(keyword in low for keyword in _PHYSICAL_ADAPTER_KEYWORDS)


def _parse_windows_ipconfig(output: str) -> list[NetworkCandidate]:
    """Parse `ipconfig` output (English or Chinese Windows) into candidates."""
    candidates: list[NetworkCandidate] = []
    current_adapter = ""
    current_ips: list[str] = []
    has_ipv4_gateway = False

    def flush() -> None:
        nonlocal current_ips, has_ipv4_gateway
        for ip in current_ips:
            candidates.append(
                NetworkCandidate(
                    ip=ip,
                    adapter=current_adapter,
                    has_gateway=has_ipv4_gateway,
                )
            )
        current_ips = []
        has_ipv4_gateway = False

    for raw_line in output.splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        # Section header starts at column 0 and ends with ':'
        if not line[0].isspace() and line.endswith(":"):
            flush()
            current_adapter = line[:-1].strip()
            continue

        stripped = line.strip()
        low = stripped.lower()

        if "ipv4" in low or "ip address" in low or "ip 地址" in low:
            # Extract after the colon so labels aren't matched
            _, _, rhs = stripped.partition(":")
            m = _IPV4_RE.search(rhs)
            if m and is_private_lan_ipv4(m.group(1)):
                current_ips.append(m.group(1))
        elif "default gateway" in low or "默认网关" in low:
            _, _, rhs = stripped.partition(":")
            m = _IPV4_RE.search(rhs)
            if m:
                try:
                    gw = ipaddress.IPv4Address(m.group(1))
                    if not gw.is_unspecified:
                        has_ipv4_gateway = True
                except ValueError:
                    pass

    flush()
    return candidates


def _probe_udp_route_ip() -> Optional[str]:
    """Ask OS routing table for preferred outbound local IPv4 (sends no packets)."""
    targets = (("223.5.5.5", 80), ("8.8.8.8", 80), ("192.168.1.1", 80))
    for host, port in targets:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(0.2)
            sock.connect((host, port))
            ip = sock.getsockname()[0]
            if is_private_lan_ipv4(ip):
                return ip
        except OSError:
            continue
        finally:
            sock.close()
    return None


def _collect_hostname_ips() -> list[NetworkCandidate]:
    candidates: list[NetworkCandidate] = []
    seen: set[str] = set()
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return candidates
    for info in infos:
        ip = info[4][0]
        if ip not in seen and is_private_lan_ipv4(ip):
            seen.add(ip)
            candidates.append(NetworkCandidate(ip=ip, adapter="", has_gateway=False))
    return candidates


def _collect_windows_ipconfig_candidates() -> list[NetworkCandidate]:
    if sys.platform != "win32":
        return []
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        raw = subprocess.check_output(
            ["ipconfig"],
            stderr=subprocess.DEVNULL,
            timeout=2.0,
            creationflags=creationflags,
        )
    except (OSError, subprocess.SubprocessError):
        return []

    # Windows cmd/ipconfig writes in the OEM code page (e.g. cp936 on zh-CN Windows)
    for encoding in ("oem", "gbk", "utf-8"):
        try:
            text = raw.decode(encoding)
            break
        except (LookupError, UnicodeDecodeError):
            continue
    else:
        text = raw.decode("utf-8", errors="replace")

    return _parse_windows_ipconfig(text)


def _score_candidate(cand: NetworkCandidate, udp_ip: Optional[str] = None) -> int:
    """Rank LAN IPv4 candidates; higher score is preferred."""
    score = 0
    addr = ipaddress.IPv4Address(cand.ip)
    is_virtual_name = bool(cand.adapter) and _is_virtual_adapter_name(cand.adapter)
    is_physical_name = bool(cand.adapter) and _is_physical_adapter_name(cand.adapter)
    is_virtual_subnet = any(addr in net for net in _VIRTUAL_SUBNETS)

    if is_virtual_name:
        score -= 200
    elif is_physical_name:
        score += 80

    if is_virtual_subnet:
        score -= 120

    if cand.has_gateway:
        score += 90 if not is_virtual_name else 10

    if udp_ip and cand.ip == udp_ip:
        # Strong bonus for OS default route, unless it belongs to a virtual/VPN adapter
        score += 70 if not (is_virtual_name or is_virtual_subnet) else 5

    # Home routers overwhelmingly allocate 192.168.x.x or 10.x.x.x;
    # Hyper-V / WSL / Docker frequently allocate 172.16-31.x.x.
    if addr in ipaddress.IPv4Network("192.168.0.0/16"):
        score += 30
    elif addr in ipaddress.IPv4Network("10.0.0.0/8"):
        score += 20
    elif addr in ipaddress.IPv4Network("172.16.0.0/12"):
        score += 5

    return score


def select_best_lan_ip(
    candidates: Iterable[NetworkCandidate],
    udp_ip: Optional[str] = None,
) -> str:
    """Choose the best LAN IPv4 from a set of candidates, falling back to 127.0.0.1."""
    merged: dict[str, NetworkCandidate] = {}
    for cand in candidates:
        if not is_private_lan_ipv4(cand.ip):
            continue
        prev = merged.get(cand.ip)
        if prev is None:
            merged[cand.ip] = cand
        else:
            # Prefer richer metadata (adapter name / gateway info)
            merged[cand.ip] = NetworkCandidate(
                ip=cand.ip,
                adapter=prev.adapter or cand.adapter,
                has_gateway=prev.has_gateway or cand.has_gateway,
            )

    if udp_ip and is_private_lan_ipv4(udp_ip) and udp_ip not in merged:
        merged[udp_ip] = NetworkCandidate(ip=udp_ip, adapter="", has_gateway=True)

    if not merged:
        return "127.0.0.1"

    best = max(
        merged.values(),
        key=lambda c: (_score_candidate(c, udp_ip=udp_ip), c.ip),
    )
    return best.ip


def get_lan_ip() -> str:
    """Detect the best active private LAN IPv4 address for this machine."""
    udp_ip = _probe_udp_route_ip()
    candidates: list[NetworkCandidate] = []
    candidates.extend(_collect_windows_ipconfig_candidates())
    candidates.extend(_collect_hostname_ips())
    return select_best_lan_ip(candidates, udp_ip=udp_ip)


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _cert_not_before_utc(cert: x509.Certificate) -> datetime.datetime:
    if hasattr(cert, "not_valid_before_utc"):
        return cert.not_valid_before_utc
    return cert.not_valid_before.replace(tzinfo=datetime.timezone.utc)


def _cert_not_after_utc(cert: x509.Certificate) -> datetime.datetime:
    if hasattr(cert, "not_valid_after_utc"):
        return cert.not_valid_after_utc
    return cert.not_valid_after.replace(tzinfo=datetime.timezone.utc)


def _generate_rsa_key(key_size: int = 2048) -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=key_size)


def _write_key_pem(path: Path, key: rsa.RSAPrivateKey) -> None:
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    path.write_bytes(pem)


def _write_cert_pem(path: Path, cert: x509.Certificate) -> None:
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _load_cert_and_key(
    cert_path: Path,
    key_path: Path,
) -> tuple[Optional[x509.Certificate], Optional[rsa.RSAPrivateKey]]:
    if not (cert_path.is_file() and key_path.is_file()):
        return None, None
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey):
            return None, None
        return cert, key
    except Exception:
        return None, None


def _is_ca_valid(
    ca_cert: Optional[x509.Certificate],
    ca_key: Optional[rsa.RSAPrivateKey],
    now: datetime.datetime,
) -> bool:
    if ca_cert is None or ca_key is None:
        return False
    # Check key matches cert
    if ca_cert.public_key().public_numbers() != ca_key.public_key().public_numbers():
        return False
    if _cert_not_before_utc(ca_cert) > now:
        return False
    if _cert_not_after_utc(ca_cert) <= now + datetime.timedelta(days=CERT_RENEW_THRESHOLD_DAYS):
        return False
    try:
        bc = ca_cert.extensions.get_extension_for_class(x509.BasicConstraints).value
        return bool(bc.ca)
    except x509.ExtensionNotFound:
        return False


def _create_root_ca(now: datetime.datetime) -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    ca_key = _generate_rsa_key(2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Home Library"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Home Library Local Root CA"),
        ]
    )
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=CA_VALIDITY_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
    )
    ca_cert = builder.sign(private_key=ca_key, algorithm=hashes.SHA256())
    return ca_cert, ca_key


def _expected_sans(lan_ip: str) -> tuple[set[str], set[ipaddress.IPv4Address | ipaddress.IPv6Address]]:
    dns_names: set[str] = {"localhost"}
    ip_addrs: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = {
        ipaddress.IPv4Address("127.0.0.1")
    }
    cleaned = lan_ip.strip()
    if cleaned:
        try:
            ip_addrs.add(ipaddress.ip_address(cleaned))
        except ValueError:
            dns_names.add(cleaned)
    return dns_names, ip_addrs


def _is_server_cert_valid(
    server_cert: Optional[x509.Certificate],
    server_key: Optional[rsa.RSAPrivateKey],
    ca_cert: x509.Certificate,
    lan_ip: str,
    now: datetime.datetime,
) -> bool:
    if server_cert is None or server_key is None:
        return False
    if server_cert.public_key().public_numbers() != server_key.public_key().public_numbers():
        return False
    if server_cert.issuer != ca_cert.subject:
        return False
    if _cert_not_before_utc(server_cert) > now:
        return False
    if _cert_not_after_utc(server_cert) <= now + datetime.timedelta(days=CERT_RENEW_THRESHOLD_DAYS):
        return False

    # Verify cryptographic signature against the current CA certificate
    try:
        ca_pub = ca_cert.public_key()
        assert isinstance(ca_pub, rsa.RSAPublicKey)
        ca_pub.verify(
            server_cert.signature,
            server_cert.tbs_certificate_bytes,
            padding.PKCS1v15(),
            server_cert.signature_hash_algorithm,  # type: ignore[arg-type]
        )
    except Exception:
        return False

    # Verify required SANs (localhost, 127.0.0.1, and current lan_ip)
    try:
        san = server_cert.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value
    except x509.ExtensionNotFound:
        return False

    present_dns = set(san.get_values_for_type(x509.DNSName))
    present_ips = set(san.get_values_for_type(x509.IPAddress))
    expected_dns, expected_ips = _expected_sans(lan_ip)

    return expected_dns.issubset(present_dns) and expected_ips.issubset(present_ips)


def _create_server_cert(
    ca_cert: x509.Certificate,
    ca_key: rsa.RSAPrivateKey,
    lan_ip: str,
    now: datetime.datetime,
) -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    server_key = _generate_rsa_key(2048)
    expected_dns, expected_ips = _expected_sans(lan_ip)

    san_entries: list[x509.GeneralName] = [
        x509.DNSName(name) for name in sorted(expected_dns)
    ]
    san_entries.extend(
        x509.IPAddress(addr) for addr in sorted(expected_ips, key=str)
    )

    cn = lan_ip.strip() or "localhost"
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Home Library"),
            x509.NameAttribute(NameOID.COMMON_NAME, cn),
        ]
    )

    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=SERVER_VALIDITY_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
    )
    server_cert = builder.sign(private_key=ca_key, algorithm=hashes.SHA256())
    return server_cert, server_key


def ensure_local_certs(cert_dir: Union[Path, str], lan_ip: str) -> dict[str, Union[Path, str]]:
    """Ensure local Root CA and SAN-matched server certificate exist in `cert_dir`.

    Automatically regenerates the server cert if `lan_ip` changed, the cert is
    within 30 days of expiration, or it does not validate against the local CA.
    """
    target_dir = Path(cert_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    ca_cert_path = target_dir / "ca.crt"
    ca_key_path = target_dir / "ca.key"
    server_cert_path = target_dir / "server.crt"
    server_key_path = target_dir / "server.key"

    now = _utcnow()

    ca_cert, ca_key = _load_cert_and_key(ca_cert_path, ca_key_path)
    if not _is_ca_valid(ca_cert, ca_key, now):
        ca_cert, ca_key = _create_root_ca(now)
        _write_cert_pem(ca_cert_path, ca_cert)
        _write_key_pem(ca_key_path, ca_key)

    assert ca_cert is not None and ca_key is not None

    server_cert, server_key = _load_cert_and_key(server_cert_path, server_key_path)
    if not _is_server_cert_valid(server_cert, server_key, ca_cert, lan_ip, now):
        server_cert, server_key = _create_server_cert(ca_cert, ca_key, lan_ip, now)
        _write_cert_pem(server_cert_path, server_cert)
        _write_key_pem(server_key_path, server_key)

    return {
        "ca_cert": ca_cert_path,
        "server_cert": server_cert_path,
        "server_key": server_key_path,
        "lan_ip": lan_ip,
    }


def generate_qr_svg(url: str) -> str:
    """Generate a self-contained inline pure-SVG QR code string for `url`."""
    if qrcode is None:
        raise RuntimeError("`qrcode` package is required to generate local QR SVG.")

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)

    img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
    svg_elem = img.get_image()

    # Ensure crisp high-contrast white backing inside SVG so phones scan reliably
    # even when the desktop UI is in Dark Mode.
    view_box = svg_elem.attrib.get("viewBox")
    if not view_box:
        w = svg_elem.attrib.get("width", "100").replace("mm", "")
        h = svg_elem.attrib.get("height", "100").replace("mm", "")
        view_box = f"0 0 {w} {h}"
        svg_elem.attrib["viewBox"] = view_box

    svg_elem.attrib["role"] = "img"
    svg_elem.attrib["aria-label"] = f"QR code for {url}"

    # Strip fixed millimeter units so CSS controls sizing cleanly
    svg_elem.attrib.pop("width", None)
    svg_elem.attrib.pop("height", None)

    if svg_elem.tag.startswith("{"):
        ns = svg_elem.tag[1:].partition("}")[0]
        svg_elem.attrib.pop("xmlns", None)
        ET.register_namespace("", ns)
        bg_rect = ET.Element(
            f"{{{ns}}}rect",
            attrib={"width": "100%", "height": "100%", "fill": "#FFFFFF"},
        )
    else:
        svg_elem.attrib.setdefault("xmlns", "http://www.w3.org/2000/svg")
        bg_rect = ET.Element(
            "rect",
            attrib={"width": "100%", "height": "100%", "fill": "#FFFFFF"},
        )
    svg_elem.insert(0, bg_rect)

    return ET.tostring(svg_elem, encoding="unicode")


def get_lan_info(
    http_port: int = 8765,
    https_port: int = 8766,
    cert_dir: Union[Path, str] = Path("data/certs"),
    https_enabled: Optional[bool] = None,
) -> dict[str, Union[str, bool]]:
    """Return LAN URLs, pure-SVG QR codes, and HTTPS/CA availability."""
    lan_ip = get_lan_ip()
    cert_path = Path(cert_dir)
    ca_cert_available = (cert_path / "ca.crt").is_file()
    server_certs_ready = (
        (cert_path / "server.crt").is_file() and (cert_path / "server.key").is_file()
    )
    if https_enabled is None:
        https_enabled = bool(https_port) and server_certs_ready

    http_url = f"http://{lan_ip}:{http_port}"
    https_url = f"https://{lan_ip}:{https_port}"
    mobile_http_url = f"{http_url}/mobile"
    mobile_https_url = f"{https_url}/mobile"

    return {
        "lan_ip": lan_ip,
        "http_url": http_url,
        "https_url": https_url,
        "mobile_http_url": mobile_http_url,
        "mobile_https_url": mobile_https_url,
        "qr_https_svg": generate_qr_svg(mobile_https_url),
        "qr_http_svg": generate_qr_svg(mobile_http_url),
        "https_enabled": bool(https_enabled),
        "ca_cert_available": ca_cert_available,
        "ca_cert_url": "/api/lan/ca.crt",
    }
