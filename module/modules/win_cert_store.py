"""
Windows 系统证书库加载兜底。

Python 在 Windows 上创建默认 SSL 上下文时，会把系统「中间证书」和「受信任的根证书」
各拼成一整批交给 OpenSSL 加载（ssl.SSLContext._load_windows_store_certs）。只要其中有
证书互相冲突，整批就失败，报 `ssl.SSLError: [X509] unknown error`。已知触发场景：某些
软件反复往根证书库里装同名的自签名根证书（实测 30 张 CN=kksp），Python 3.11 自带的
OpenSSL 3.0 加载时其中几张两两冲突。

binance 客户端依赖的 aiohttp 在 import 时就创建默认上下文，于是连导入都失败，数据更新全挂。

兜底做法：先按默认方式试一次，正常就什么都不改；失败了才把这一步换成逐张加载，跳过
加载不了的证书。跳过证书只会让信任范围变小，不会放宽任何校验。
"""

import ssl
import sys
import warnings

_ORIGINAL = getattr(ssl.SSLContext, "_load_windows_store_certs", None)

# installed：是否已换成逐张加载；skipped：最近一次加载时每个证书库跳过的张数
_state = {"installed": False, "skipped": {}}


def _load_one_by_one(self, storename, purpose):
    """与标准库同名方法的筛选规则一致，只是逐张加载、跳过加载失败的证书。"""
    certs = bytearray()
    skipped = 0
    try:
        for cert, encoding, trust in ssl.enum_certificates(storename):
            # CA 证书不会是 PKCS#7 编码；只取对该用途受信任的证书
            if encoding != "x509_asn":
                continue
            if not (trust is True or purpose.oid in trust):
                continue
            try:
                self.load_verify_locations(cadata=cert)
            except ssl.SSLError:
                skipped += 1
                continue
            certs.extend(cert)
    except PermissionError:
        warnings.warn("unable to enumerate Windows certificate store")
    _state["skipped"][storename] = skipped
    return certs


def _note(text):
    # 控制台可能是 cp950 等非 UTF-8 编码；提示信息打印失败不能影响后续导入
    try:
        print(text, file=sys.stderr)
    except (UnicodeEncodeError, OSError, ValueError):
        pass


def ensure_cert_store_loadable():
    """在导入 aiohttp / binance 之前调用。可重复调用。返回是否启用了逐张加载。"""
    if sys.platform != "win32" or _ORIGINAL is None or not hasattr(ssl, "enum_certificates"):
        return False
    if _state["installed"]:
        return True
    try:
        ssl.create_default_context()
        return False
    except ssl.SSLError:
        pass

    ssl.SSLContext._load_windows_store_certs = _load_one_by_one
    _state["installed"] = True
    try:
        ssl.create_default_context()
    except ssl.SSLError:
        # 还失败说明不是证书库冲突的问题，交给后续导入照常报错，不在这里掩盖
        return True
    skipped = sum(_state["skipped"].values())
    _note(
        f"[QTBS] Windows 证书库里有 {skipped} 张证书无法一起加载（常见于软件重复安装的同名根证书），"
        "已跳过，其余证书照常用于 HTTPS 校验。"
    )
    return True
