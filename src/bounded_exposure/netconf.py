"""A small NETCONF client and the device driver built on it.

The client speaks NETCONF 1.0 and 1.1 framing over a UNIX socket or over the
system's ``ssh`` program, and needs nothing outside the standard library. The
driver keeps the revert-timer contract with the confirmed commit of RFC 6241:
every pending commit carries a persist token, so it outlives the session that
made it and only its timer, a confirming commit or a cancel ends it.
"""

from __future__ import annotations

import math
import os
import pwd
import socket
import subprocess
import xml.etree.ElementTree as ElementTree
from typing import Callable
from xml.sax.saxutils import escape

from .devices import ContractError, Unreachable
from .network import Node

BASE = "urn:ietf:params:xml:ns:netconf:base:1.0"
LAB = "urn:bounded-exposure:lab"
ANY = "*"
_END = b"]]>]]>"


class RpcError(Exception):
    """The server answered an RPC with an error."""


class Session:
    """One NETCONF session over a pair of byte streams."""

    def __init__(self, read: Callable[[int], bytes], write: Callable[[bytes], None],
                 close: Callable[[], None]) -> None:
        self._read, self._write, self._close = read, write, close
        self._buffer = b""
        self._chunked = False
        self._count = 0
        hello = (f'<hello xmlns="{BASE}"><capabilities>'
                 "<capability>urn:ietf:params:netconf:base:1.0</capability>"
                 "<capability>urn:ietf:params:netconf:base:1.1</capability>"
                 "</capabilities></hello>")
        self._write(hello.encode() + _END)
        greeting = self._receive()
        self._chunked = b"urn:ietf:params:netconf:base:1.1" in greeting

    @classmethod
    def unix(cls, path: str, user: str | None = None, timeout: float = 10.0) -> "Session":
        """Connect to a netopeer2 server that listens on a UNIX socket.

        netopeer2 expects the user name of the connecting process first, ended
        by a zero byte; by default it is the name of the current user. A server
        that does not answer within ``timeout`` seconds counts as unreachable.
        """
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall((user or pwd.getpwuid(os.getuid()).pw_name).encode() + b"\0")
        return cls(sock.recv, sock.sendall, sock.close)

    @classmethod
    def ssh(cls, host: str, port: int = 830, user: str | None = None,
            options: tuple[str, ...] = ()) -> "Session":
        """Connect through the system's ``ssh`` program to the netconf subsystem."""
        target = f"{user}@{host}" if user else host
        process = subprocess.Popen(
            ["ssh", "-s", "-p", str(port), "-o", "BatchMode=yes", *options, target, "netconf"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        def write(data: bytes) -> None:
            process.stdin.write(data)
            process.stdin.flush()

        def close() -> None:
            process.stdin.close()
            process.wait(timeout=10)

        return cls(lambda size: os.read(process.stdout.fileno(), size), write, close)

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        try:
            self._send(f'<rpc xmlns="{BASE}" message-id="close"><close-session/></rpc>')
            self._receive()
        except (OSError, ConnectionError):
            pass
        self._close()

    def rpc(self, body: str) -> ElementTree.Element:
        """Send one RPC and return its reply; raise :class:`RpcError` on an error reply."""
        self._count += 1
        self._send(f'<rpc xmlns="{BASE}" message-id="{self._count}">{body}</rpc>')
        reply = ElementTree.fromstring(self._receive())
        error = reply.find(f"{{{BASE}}}rpc-error")
        if error is not None:
            raise RpcError(" ".join(text.strip() for text in error.itertext() if text.strip()))
        return reply

    def _send(self, message: str) -> None:
        data = message.encode()
        if self._chunked:
            self._write(b"\n#%d\n" % len(data) + data + b"\n##\n")
        else:
            self._write(data + _END)

    def _fill(self) -> None:
        data = self._read(65536)
        if not data:
            raise ConnectionError("the NETCONF session closed")
        self._buffer += data

    def _take(self, size: int) -> bytes:
        while len(self._buffer) < size:
            self._fill()
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data

    def _line(self) -> bytes:
        while b"\n" not in self._buffer:
            self._fill()
        line, _, self._buffer = self._buffer.partition(b"\n")
        return line

    def _receive(self) -> bytes:
        if not self._chunked:
            while _END not in self._buffer:
                self._fill()
            message, _, self._buffer = self._buffer.partition(_END)
            return message.strip()
        message = b""
        while True:
            self._take(1)
            header = self._line()
            if header == b"##":
                return message
            message += self._take(int(header[1:]))


def part_to_xml(part: tuple) -> str:
    """The configuration of one device as the ``router`` container of the lab model."""
    cost, static, deny, shutdown, export_denied, export_attribute, leaked = part
    down = {peer for _, peer in shutdown}
    text = lambda value: escape(ANY if value is None else str(value))
    lines = [f'<router xmlns="{LAB}">']
    for (_, peer), value in sorted(cost):
        lines.append(f"<interface><peer>{text(peer)}</peer><cost>{value}</cost>"
                     f"<shutdown>{'true' if peer in down else 'false'}</shutdown></interface>")
    for _, destination, hop in sorted(static):
        lines.append(f"<static-route><destination>{text(destination)}</destination>"
                     f"<next-hop>{text(hop)}</next-hop></static-route>")
    for _, source, destination, service in sorted(deny, key=repr):
        lines.append(f"<deny><source>{text(source)}</source><destination>{text(destination)}"
                     f"</destination><service>{text(service)}</service></deny>")
    attributes = dict(export_attribute)
    for neighbour, prefix in sorted(set(export_denied) | set(attributes)):
        entry = f"<export><neighbour>{text(neighbour)}</neighbour><prefix>{text(prefix)}</prefix>"
        entry += f"<advertise>{'false' if (neighbour, prefix) in export_denied else 'true'}</advertise>"
        if (neighbour, prefix) in attributes:
            entry += f"<attribute>{attributes[(neighbour, prefix)]}</attribute>"
        lines.append(entry + "</export>")
    for neighbour, prefix in sorted(leaked):
        lines.append(f"<leak><neighbour>{text(neighbour)}</neighbour>"
                     f"<prefix>{text(prefix)}</prefix></leak>")
    lines.append("</router>")
    return "".join(lines)


def part_from_xml(router: ElementTree.Element | None, device: Node) -> tuple:
    """The inverse of :func:`part_to_xml`, for the device named ``device``."""
    cost, static, deny, shutdown, denied, attributes, leaked = [], set(), set(), set(), set(), [], set()
    name = lambda value: None if value == ANY else value
    for child in router if router is not None else ():
        tag = child.tag.rpartition("}")[2]
        field = {leaf.tag.rpartition("}")[2]: (leaf.text or "") for leaf in child}
        if tag == "interface":
            cost.append(((device, field["peer"]), int(field["cost"])))
            if field.get("shutdown") == "true":
                shutdown.add((device, field["peer"]))
        elif tag == "static-route":
            static.add((device, field["destination"], field["next-hop"]))
        elif tag == "deny":
            deny.add((device, name(field["source"]), name(field["destination"]), name(field["service"])))
        elif tag == "export":
            key = (field["neighbour"], field["prefix"])
            if field.get("advertise") == "false":
                denied.add(key)
            if "attribute" in field:
                attributes.append((key, int(field["attribute"])))
        elif tag == "leak":
            leaked.add((field["neighbour"], field["prefix"]))
    return (tuple(sorted(cost)), frozenset(static), frozenset(deny), frozenset(shutdown),
            frozenset(denied), tuple(sorted(attributes)), frozenset(leaked))


class NetconfDevice:
    """A router driven over NETCONF with the confirmed commit of RFC 6241 (level 2).

    ``connect`` opens a new session; the driver opens one per operation, so a
    failure of the controller never ends a pending commit early. A commit
    discards any leftover of an earlier attempt, locks the candidate datastore,
    edits it, commits and unlocks, so no other session can slip an edit into
    the commit. The lock does not span the gateway's metering: between
    commits the gateway is assumed to be the only writer. ``token`` is the
    persist token of the router's commits; pass one that cannot be guessed.
    """

    level = 2

    def __init__(self, name: Node, connect: Callable[[], Session], token: str | None = None) -> None:
        self.name = name
        self._connect = connect
        self._token = token or f"bounded-exposure-{name}"
        self._pending = False

    def _run(self, *bodies: str) -> ElementTree.Element:
        try:
            with self._connect() as session:
                for body in bodies:
                    reply = session.rpc(body)
                return reply
        except (OSError, ConnectionError) as error:
            raise Unreachable(self.name) from error

    def _commit(self, timeout: float) -> str:
        # netopeer2 recognises a follow-up by the persist token of the pending
        # commit and refuses a persist-id in a confirmed commit; persist-id is
        # for the confirming commit and the cancel.
        return (f"<commit><confirmed/><confirm-timeout>{max(1, math.ceil(timeout))}</confirm-timeout>"
                f"<persist>{self._token}</persist></commit>")

    def commit(self, now: float, part: tuple, timeout: float) -> None:
        replace = part_to_xml(part).replace(
            "<router ", f'<router xmlns:nc="{BASE}" nc:operation="replace" ', 1)
        try:
            self._run("<discard-changes/>", "<lock><target><candidate/></target></lock>",
                      f"<edit-config><target><candidate/></target><config>{replace}</config>"
                      "</edit-config>", self._commit(timeout),
                      "<unlock><target><candidate/></target></unlock>")
        except RpcError as error:
            raise ContractError(f"{self.name}: {error}") from error
        self._pending = True

    def refresh(self, now: float, timeout: float) -> None:
        if self._pending:
            self._run(self._commit(timeout))

    def confirm(self, now: float) -> None:
        if self._pending:
            self._run(f"<commit><persist-id>{self._token}</persist-id></commit>")
            self._pending = False

    def cancel(self, now: float) -> None:
        if self._pending:
            self._run(f"<cancel-commit><persist-id>{self._token}</persist-id></cancel-commit>")
            self._pending = False

    def forget(self) -> None:
        """Note that the device's own timer has ended the pending commit."""
        self._pending = False

    def adopt(self) -> None:
        """Take charge of a commit that another gateway left pending on the device."""
        self._pending = True

    def running(self) -> tuple:
        """The configuration in the device's running datastore."""
        reply = self._run(f'<get-config><source><running/></source><filter type="subtree">'
                          f'<router xmlns="{LAB}"/></filter></get-config>')
        return part_from_xml(reply.find(f"{{{BASE}}}data/{{{LAB}}}router"), self.name)
