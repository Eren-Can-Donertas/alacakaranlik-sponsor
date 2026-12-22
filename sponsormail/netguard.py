"""Süreç içi ağ kilidi: yalnız loopback (127.0.0.1 / ::1 / localhost) bağlantılarına izin verir.

Demo modunda varsayılan olarak açılır; otomatik testler de bununla çalışır. Böylece sahte veriyle çalışırken
hiçbir koşulda gerçek bir posta sunucusuna veya dış adrese bağlantı kurulmaz. (Bu yalnız bu süreci kapsar;
tarayıcıda açılan bağlantılar gibi dış programları etkilemez.)
"""
from __future__ import annotations

import ipaddress
import socket

_LOCAL_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
_orig: dict = {}


class NetworkBlocked(OSError):
    pass


def _is_local(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    h = str(host).strip("[]").split("%", 1)[0].lower()
    if h in _LOCAL_NAMES:
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _check_address(family, address) -> None:
    if family in (socket.AF_INET, getattr(socket, "AF_INET6", None)) and isinstance(address, tuple):
        if not _is_local(address[0]):
            raise NetworkBlocked(f"Demo/test modunda dış ağ bağlantısı kapalı: {address[0]}")


def is_blocking() -> bool:
    return bool(_orig)


def block_external() -> None:
    if _orig:
        return
    _orig["connect"] = socket.socket.connect
    _orig["connect_ex"] = socket.socket.connect_ex
    _orig["getaddrinfo"] = socket.getaddrinfo

    def connect(self, address):
        _check_address(self.family, address)
        return _orig["connect"](self, address)

    def connect_ex(self, address):
        _check_address(self.family, address)
        return _orig["connect_ex"](self, address)

    def getaddrinfo(host, *args, **kwargs):
        if not _is_local(host):
            raise NetworkBlocked(f"Demo/test modunda dış ağ bağlantısı kapalı: {host}")
        return _orig["getaddrinfo"](host, *args, **kwargs)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    socket.getaddrinfo = getaddrinfo


def unblock() -> None:
    if not _orig:
        return
    socket.socket.connect = _orig.pop("connect")
    socket.socket.connect_ex = _orig.pop("connect_ex")
    socket.getaddrinfo = _orig.pop("getaddrinfo")
