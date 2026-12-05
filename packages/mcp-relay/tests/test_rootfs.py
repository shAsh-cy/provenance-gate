"""The private root's layout: listed paths resolve as on the host, nothing else exists."""

from __future__ import annotations

import pytest
from mcp_relay.sandbox import rootfs


class FakeFs:
    def __init__(self, dirs: set[str], files: set[str], links: dict[str, str]) -> None:
        self.dirs, self.files, self.links = dirs, files, links

    def readlink(self, path: str) -> str | None:
        return self.links.get(path)

    def kind(self, path: str) -> str | None:
        return "dir" if path in self.dirs else "file" if path in self.files else None


HOST = FakeFs(
    dirs={
        "/usr",
        "/usr/lib",
        "/usr/bin",
        "/etc",
        "/home/u/py/3.13.1",
        "/home/u/py/3.13.1/bin",
        "/home/u/venv",
        "/home/u/venv/bin",
        "/tmp/work",
    },
    files={"/home/u/py/3.13.1/bin/python3.13", "/etc/hosts"},
    links={
        "/lib": "usr/lib",
        "/home/u/py/3.13": "3.13.1",
        "/home/u/venv/bin/python": "/home/u/py/3.13/bin/python3.13",
    },
)


def test_resolve_follows_relative_and_absolute_links_and_records_them() -> None:
    real, passed = rootfs.resolve("/home/u/venv/bin/python", HOST)
    assert real == "/home/u/py/3.13.1/bin/python3.13"
    assert passed == (
        ("/home/u/venv/bin/python", "/home/u/py/3.13/bin/python3.13"),
        ("/home/u/py/3.13", "3.13.1"),
    )


def test_resolve_refuses_a_link_loop() -> None:
    loop = FakeFs(set(), set(), {"/a": "/b", "/b": "/a"})
    with pytest.raises(OSError, match="too many symlinks"):
        rootfs.resolve("/a/x", loop)


def test_layout_binds_outermost_real_paths_and_recreates_links_outside_them() -> None:
    out = rootfs.layout(
        ["/lib", "/usr", "/etc/hosts", "/home/u/py/3.13", "/home/u/venv", "/missing"],
        HOST,
        also_resolve=["/home/u/venv/bin/python"],
    )
    assert out.binds == (
        ("/usr", "dir"),
        ("/etc/hosts", "file"),
        ("/home/u/venv", "dir"),
        ("/home/u/py/3.13.1", "dir"),
    )
    # /lib and the version link are recreated; the venv's own link lives in a bind.
    assert out.links == (("/home/u/py/3.13", "3.13.1"), ("/lib", "usr/lib"))


def test_layout_of_the_command_alone_binds_nothing() -> None:
    out = rootfs.layout([], HOST, also_resolve=["/home/u/venv/bin/python"])
    assert out.binds == ()
    assert ("/home/u/py/3.13", "3.13.1") in out.links


def test_unlisted_paths_get_no_bind() -> None:
    out = rootfs.layout(["/tmp/work"], HOST)
    assert out.binds == (("/tmp/work", "dir"),)
    assert out.links == ()
