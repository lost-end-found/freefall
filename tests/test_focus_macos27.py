"""`lsappinfo` prints another format on macOS 27: both are read."""

import pytest

from freefall.act.focus import MacFrontApp

OLD = {
    "front": "ASN:0x0-0x39f29ef:",
    "pid": '"pid"=10323',
    "bundleid": '"CFBundleIdentifier"="com.example.app"',
    "name": '"LSDisplayName"="My App"',
}
TAIL = " !cgsConnection !signalled type=[ NULL ]  flavor=[ NULL ]  Version=[ NULL ]  Arch=!!none "
NEW = {
    "front": "ASN:0x0-0x39f29ef:",
    "pid": f"[ NULL ]  [ NULL ]  \n    bundleID=[ NULL ] \n    pid = 10323{TAIL}",
    "bundleid": f'[ NULL ]  ASN:0x0-0x39f29ef: (in front) \n    bundleID="com.example.app"\n{TAIL}',
    "name": f'"My App" ASN:0x0-0x39f29ef: (in front) \n    bundleID=[ NULL ] \n{TAIL}',
}
NONE = {
    "front": "ASN:0x0-0x1:",
    "pid": f"[ NULL ]  [ NULL ]  \n    bundleID=[ NULL ] \n{TAIL}",
    "bundleid": f"[ NULL ]  ASN:0x0-0x1: \n    bundleID=[ NULL ] \n{TAIL}",
    "name": f"[ NULL ]  ASN:0x0-0x1: \n    bundleID=[ NULL ] \n{TAIL}",
}


def reader(monkeypatch, replies):
    front = MacFrontApp()
    monkeypatch.setattr(front, "_run", lambda *a: replies["front" if a[0] == "front" else a[2]])
    return front


@pytest.mark.parametrize("replies", [OLD, NEW])
def test_reads_both_formats(monkeypatch, replies):
    front = reader(monkeypatch, replies)
    assert (front.front_pid(), front.bundle_id(1), front.app_name(1)) == (10323, "com.example.app", "My App")


def test_missing_values_stay_unknown(monkeypatch):
    front = reader(monkeypatch, NONE)
    assert (front.front_pid(), front.bundle_id(1), front.app_name(1)) == (None, None, None)
