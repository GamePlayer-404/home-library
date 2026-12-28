"""Tests for backend.lan_tls: LAN IP selection, local CA/TLS cert provisioning, and SVG QR."""

from __future__ import annotations

import datetime
import ipaddress
import ssl
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from backend import lan_tls


def test_is_private_lan_ipv4():
    assert lan_tls.is_private_lan_ipv4("192.168.1.42") is True
    assert lan_tls.is_private_lan_ipv4("10.0.0.15") is True
    assert lan_tls.is_private_lan_ipv4("172.16.5.9") is True
    assert lan_tls.is_private_lan_ipv4("172.31.255.1") is True

    # Loopback, link-local, public, CGNAT, invalid
    assert lan_tls.is_private_lan_ipv4("127.0.0.1") is False
    assert lan_tls.is_private_lan_ipv4("169.254.12.34") is False
    assert lan_tls.is_private_lan_ipv4("8.8.8.8") is False
    assert lan_tls.is_private_lan_ipv4("100.64.0.5") is False
    assert lan_tls.is_private_lan_ipv4("not-an-ip") is False


def test_parse_windows_ipconfig_prefers_real_ethernet_over_wsl_and_vpn():
    sample_ipconfig = """
Windows IP Configuration

Ethernet adapter vEthernet (WSL (Hyper-V firewall)):

   Connection-specific DNS Suffix  . :
   IPv4 Address. . . . . . . . . . . : 172.24.160.1
   Subnet Mask . . . . . . . . . . . : 255.255.240.0
   Default Gateway . . . . . . . . . :

Ethernet adapter VMware Network Adapter VMnet8:

   IPv4 Address. . . . . . . . . . . : 192.168.111.1
   Subnet Mask . . . . . . . . . . . : 255.255.255.0
   Default Gateway . . . . . . . . . :

Unknown adapter Clash Meta:

   IPv4 Address. . . . . . . . . . . : 198.18.0.1
   Subnet Mask . . . . . . . . . . . : 255.255.0.0
   Default Gateway . . . . . . . . . : 198.18.0.2

Wireless LAN adapter WLAN:

   Connection-specific DNS Suffix  . : lan
   IPv4 Address. . . . . . . . . . . : 192.168.31.88
   Subnet Mask . . . . . . . . . . . : 255.255.255.0
   Default Gateway . . . . . . . . . : 192.168.31.1
"""
    candidates = lan_tls._parse_windows_ipconfig(sample_ipconfig)
    chosen = lan_tls.select_best_lan_ip(candidates, udp_ip="198.18.0.1")
    assert chosen == "192.168.31.88"


def test_parse_chinese_windows_ipconfig_and_docker_avoidance():
    sample_zh = """
Windows IP 配置

以太网适配器 Docker Desktop:

   IPv4 地址 . . . . . . . . . . . . : 172.17.0.1
   子网掩码  . . . . . . . . . . . . : 255.255.0.0
   默认网关. . . . . . . . . . . . . :

以太网适配器 以太网:

   IPv4 地址 . . . . . . . . . . . . : 10.10.2.55
   子网掩码  . . . . . . . . . . . . : 255.255.255.0
   默认网关. . . . . . . . . . . . . : 10.10.2.1
"""
    candidates = lan_tls._parse_windows_ipconfig(sample_zh)
    chosen = lan_tls.select_best_lan_ip(candidates, udp_ip="10.10.2.55")
    assert chosen == "10.10.2.55"


def test_select_best_lan_ip_fallback_loopback():
    assert lan_tls.select_best_lan_ip([], udp_ip=None) == "127.0.0.1"
    assert (
        lan_tls.select_best_lan_ip(
            [lan_tls.NetworkCandidate(ip="127.0.0.1", adapter="Loopback")],
            udp_ip="8.8.8.8",
        )
        == "127.0.0.1"
    )


def test_get_lan_ip_returns_valid_ipv4():
    ip = lan_tls.get_lan_ip()
    parsed = ipaddress.IPv4Address(ip)
    assert parsed.version == 4
    assert ip == "127.0.0.1" or lan_tls.is_private_lan_ipv4(ip)


def test_ensure_local_certs_creates_ca_and_server_with_sans(tmp_path: Path):
    cert_dir = tmp_path / "certs"
    lan_ip = "192.168.50.10"

    info = lan_tls.ensure_local_certs(cert_dir, lan_ip)
    assert info["lan_ip"] == lan_ip
    assert info["ca_cert"] == cert_dir / "ca.crt"
    assert info["server_cert"] == cert_dir / "server.crt"
    assert info["server_key"] == cert_dir / "server.key"
    assert (cert_dir / "ca.crt").is_file()
    assert (cert_dir / "ca.key").is_file()
    assert (cert_dir / "server.crt").is_file()
    assert (cert_dir / "server.key").is_file()

    ca_cert = x509.load_pem_x509_certificate((cert_dir / "ca.crt").read_bytes())
    server_cert = x509.load_pem_x509_certificate((cert_dir / "server.crt").read_bytes())
    server_key = serialization.load_pem_private_key(
        (cert_dir / "server.key").read_bytes(), password=None
    )

    # CA has BasicConstraints(ca=True)
    ca_bc = ca_cert.extensions.get_extension_for_class(x509.BasicConstraints).value
    assert ca_bc.ca is True

    # Server cert is leaf cert signed by CA
    srv_bc = server_cert.extensions.get_extension_for_class(x509.BasicConstraints).value
    assert srv_bc.ca is False
    assert server_cert.issuer == ca_cert.subject
    eku = server_cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert ExtendedKeyUsageOID.SERVER_AUTH in eku

    # Verify cryptographic signature from CA -> server cert
    ca_pub = ca_cert.public_key()
    assert isinstance(ca_pub, rsa.RSAPublicKey)
    ca_pub.verify(
        server_cert.signature,
        server_cert.tbs_certificate_bytes,
        padding.PKCS1v15(),
        server_cert.signature_hash_algorithm,
    )

    # Verify server key matches server cert public key
    assert isinstance(server_key, rsa.RSAPrivateKey)
    assert server_cert.public_key().public_numbers() == server_key.public_key().public_numbers()

    # Verify SANs contain localhost, 127.0.0.1, and lan_ip
    san = server_cert.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value
    assert "localhost" in san.get_values_for_type(x509.DNSName)
    ips = set(san.get_values_for_type(x509.IPAddress))
    assert ipaddress.IPv4Address("127.0.0.1") in ips
    assert ipaddress.IPv4Address(lan_ip) in ips

    # Calling again with the same IP should reuse cached certs without regenerating
    ca_serial_before = ca_cert.serial_number
    srv_serial_before = server_cert.serial_number
    lan_tls.ensure_local_certs(cert_dir, lan_ip)
    ca_cert_after = x509.load_pem_x509_certificate((cert_dir / "ca.crt").read_bytes())
    srv_cert_after = x509.load_pem_x509_certificate((cert_dir / "server.crt").read_bytes())
    assert ca_cert_after.serial_number == ca_serial_before
    assert srv_cert_after.serial_number == srv_serial_before


def test_ensure_local_certs_regenerates_server_cert_on_ip_change(tmp_path: Path):
    cert_dir = tmp_path / "certs"
    lan_tls.ensure_local_certs(cert_dir, "192.168.1.20")

    ca_before = x509.load_pem_x509_certificate((cert_dir / "ca.crt").read_bytes())
    srv_before = x509.load_pem_x509_certificate((cert_dir / "server.crt").read_bytes())

    # Simulate PC moving to a different Wi-Fi / DHCP IP
    lan_tls.ensure_local_certs(cert_dir, "192.168.8.99")

    ca_after = x509.load_pem_x509_certificate((cert_dir / "ca.crt").read_bytes())
    srv_after = x509.load_pem_x509_certificate((cert_dir / "server.crt").read_bytes())

    # Root CA stays stable so phone trust does not break
    assert ca_after.serial_number == ca_before.serial_number
    # Server cert is regenerated with the new LAN IP in SANs
    assert srv_after.serial_number != srv_before.serial_number
    san = srv_after.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value
    ips = set(san.get_values_for_type(x509.IPAddress))
    assert ipaddress.IPv4Address("192.168.8.99") in ips
    assert ipaddress.IPv4Address("127.0.0.1") in ips
    assert "localhost" in san.get_values_for_type(x509.DNSName)


def test_ensure_local_certs_regenerates_near_expiry_server_cert(tmp_path: Path):
    cert_dir = tmp_path / "certs"
    lan_ip = "192.168.1.77"
    lan_tls.ensure_local_certs(cert_dir, lan_ip)

    ca_cert = x509.load_pem_x509_certificate((cert_dir / "ca.crt").read_bytes())
    ca_key = serialization.load_pem_private_key(
        (cert_dir / "ca.key").read_bytes(), password=None
    )
    srv_key = serialization.load_pem_private_key(
        (cert_dir / "server.key").read_bytes(), password=None
    )

    # Replace server.crt with one expiring in 5 days (< 30-day threshold)
    now = datetime.datetime.now(datetime.timezone.utc)
    expiring_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, lan_ip)]))
        .issuer_name(ca_cert.subject)
        .public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=5))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                    x509.IPAddress(ipaddress.IPv4Address(lan_ip)),
                ]
            ),
            critical=False,
        )
        .sign(private_key=ca_key, algorithm=hashes.SHA256())
    )
    (cert_dir / "server.crt").write_bytes(
        expiring_cert.public_bytes(serialization.Encoding.PEM)
    )

    lan_tls.ensure_local_certs(cert_dir, lan_ip)
    renewed = x509.load_pem_x509_certificate((cert_dir / "server.crt").read_bytes())
    assert renewed.serial_number != expiring_cert.serial_number
    assert lan_tls._cert_not_after_utc(renewed) > now + datetime.timedelta(days=300)


def test_generate_qr_svg_local_pure_svg():
    url = "https://192.168.1.88:8766/mobile"
    svg = lan_tls.generate_qr_svg(url)

    assert "<svg" in svg
    assert "</svg>" in svg
    assert "<path" in svg
    # Ensure it is valid XML with SVG root and no external image/script references
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert "viewBox" in root.attrib
    assert "<script" not in svg.lower()
    assert "cdn" not in svg.lower()


def test_get_lan_info_complete_payload(tmp_path: Path, monkeypatch):
    cert_dir = tmp_path / "certs"
    monkeypatch.setattr(lan_tls, "get_lan_ip", lambda: "192.168.2.42")

    # Before certs exist
    info_before = lan_tls.get_lan_info(8765, 8766, cert_dir)
    assert info_before["lan_ip"] == "192.168.2.42"
    assert info_before["http_url"] == "http://192.168.2.42:8765"
    assert info_before["https_url"] == "https://192.168.2.42:8766"
    assert info_before["mobile_http_url"] == "http://192.168.2.42:8765/mobile"
    assert info_before["mobile_https_url"] == "https://192.168.2.42:8766/mobile"
    assert info_before["https_enabled"] is False
    assert info_before["ca_cert_available"] is False
    assert "<svg" in info_before["qr_https_svg"]
    assert "<svg" in info_before["qr_http_svg"]

    # After certs exist
    lan_tls.ensure_local_certs(cert_dir, "192.168.2.42")
    info_after = lan_tls.get_lan_info(8765, 8766, cert_dir)
    assert info_after["https_enabled"] is True
    assert info_after["ca_cert_available"] is True
    assert info_after["ca_cert_url"] == "/api/lan/ca.crt"


def test_generated_certs_load_into_ssl_context(tmp_path: Path):
    cert_dir = tmp_path / "certs"
    certs = lan_tls.ensure_local_certs(cert_dir, "192.168.10.5")

    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(
        certfile=str(certs["server_cert"]),
        keyfile=str(certs["server_key"]),
    )

    client_ctx = ssl.create_default_context(cafile=str(certs["ca_cert"]))
    assert client_ctx is not None
