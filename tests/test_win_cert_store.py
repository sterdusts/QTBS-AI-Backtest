"""Windows 证书库加载兜底：整批加载失败时改为逐张加载并跳过坏证书，正常时不动标准库。"""

import ssl
import sys

import pytest

from module.modules import win_cert_store as w

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只在 Windows 上加载系统证书库")

# 结构上是 DER SEQUENCE、但不是证书：OpenSSL 解析失败，和真实环境里的坏证书一样让整批加载报错
BAD = b"\x30\x03\x02\x01\x00"


def _real_roots(n):
    out = []
    for cert, enc, trust in ssl.enum_certificates("ROOT"):
        if enc != "x509_asn" or not (trust is True or ssl.Purpose.SERVER_AUTH.oid in trust):
            continue
        if cert in out:
            continue
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        try:
            ctx.load_verify_locations(cadata=b"".join([*out, cert]))
        except ssl.SSLError:
            continue
        # Successfully loading a certificate does not make it a distinct CA.
        # Machine stores can contain trusted leaf certificates and aliases.
        if ctx.cert_store_stats()["x509_ca"] != len(out) + 1:
            continue
        out.append(cert)
        if len(out) == n:
            return out
    pytest.skip("系统根证书库里可用证书不足")


@pytest.fixture
def fake_store(monkeypatch):
    """把系统证书库换成给定内容，并把标准库方法和兜底状态恢复成未安装。"""
    monkeypatch.setattr(ssl.SSLContext, "_load_windows_store_certs", w._ORIGINAL)
    monkeypatch.setitem(w._state, "installed", False)
    monkeypatch.setitem(w._state, "skipped", {})
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)

    def use(root_entries):
        monkeypatch.setattr(ssl, "enum_certificates",
                            lambda store: list(root_entries) if store == "ROOT" else [])
    return use


def test_bad_cert_breaks_default_loading_and_fallback_skips_it(fake_store):
    good1, good2 = _real_roots(2)
    fake_store([(good1, "x509_asn", True), (BAD, "x509_asn", True), (good2, "x509_asn", True)])

    # 先确认模拟出了真实故障：标准库整批加载直接失败
    with pytest.raises(ssl.SSLError):
        ssl.create_default_context()

    assert w.ensure_cert_store_loadable() is True
    ctx = ssl.create_default_context()
    assert ctx.cert_store_stats()["x509_ca"] == 2
    assert w._state["skipped"] == {"CA": 0, "ROOT": 1}
    # 可重复调用
    assert w.ensure_cert_store_loadable() is True


def test_healthy_store_is_left_untouched(fake_store):
    good1, good2 = _real_roots(2)
    fake_store([(good1, "x509_asn", True), (good2, "x509_asn", True)])

    assert w.ensure_cert_store_loadable() is False
    assert ssl.SSLContext._load_windows_store_certs is w._ORIGINAL
    assert ssl.create_default_context().cert_store_stats()["x509_ca"] == 2


def test_fallback_keeps_purpose_and_encoding_filters(fake_store):
    good1, good2, good3 = _real_roots(3)
    fake_store([
        (good1, "x509_asn", True),
        (BAD, "x509_asn", True),
        (good2, "x509_asn", {"1.3.6.1.5.5.7.3.4"}),  # 只受信任于邮件保护，不能用于服务器认证
        (good3, "pkcs_7_asn", True),                  # 标准库同样只认 x509_asn
    ])

    assert w.ensure_cert_store_loadable() is True
    assert ssl.create_default_context().cert_store_stats()["x509_ca"] == 1
