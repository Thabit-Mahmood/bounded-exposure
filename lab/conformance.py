"""Check that a NETCONF device keeps the revert-timer contract, and report its level.

The checks follow RFC 6241: a pending commit reverts when its timer ends, to
the configuration from before the first commit of the sequence; an empty
follow-up refreshes the timer; a cancel reverts at once; a confirming commit
ends the sequence; and with a persist token none of this depends on the
session that made the commit. A device that accepts a follow-up commit on a
pending one is level 2, otherwise level 1.

The device's ``router`` configuration is restored when the checks finish.

Example:
    python lab/conformance.py --ssh r1:830 --ssh r2:830 --user root
    python lab/conformance.py --unix /run/netopeer2.sock
"""

from __future__ import annotations

import argparse
import time

from bounded_exposure.devices import ContractError
from bounded_exposure.netconf import NetconfDevice, Session


def state(value: int, name: str) -> tuple:
    """A small configuration that differs by ``value``."""
    return ((((name, "conformance-peer"), value),), frozenset(), frozenset(), frozenset(),
            frozenset(), (), frozenset())


def check(name: str, connect, timer: int) -> dict:
    device = NetconfDevice(name, connect, token=f"conformance-{name}")
    original = device.running()
    results = {}
    wait = lambda seconds: time.sleep(seconds)
    try:
        device.commit(0, state(10, name), timer)
        device.confirm(0)
        base = device.running()
        results["confirming commit keeps the change"] = base == state(10, name)

        device.commit(0, state(11, name), timer)
        applied = device.running() == state(11, name)
        wait(timer + 2)
        device.forget()
        results["timeout restores the earlier configuration"] = applied and device.running() == base

        device.commit(0, state(12, name), timer)
        try:
            device.commit(0, state(13, name), timer)
            level = 2
        except ContractError:
            level = 1
        wait(timer + 2)
        device.forget()
        results["timeout after a follow-up restores the state before the first commit"] = (
            device.running() == base)

        device.commit(0, state(14, name), timer)
        wait(timer / 2)
        device.refresh(0, timer)
        wait(timer / 2 + 1)
        held = device.running() == state(14, name)
        wait(timer / 2 + 2)
        device.forget()
        results["refresh extends the timer"] = held and device.running() == base

        device.commit(0, state(15, name), timer)
        device.cancel(0)
        results["cancel restores at once"] = device.running() == base

        device.commit(0, state(16, name), timer)
        survived = device.running() == state(16, name)
        wait(timer + 2)
        device.forget()
        results["a pending commit outlives its session, and still reverts"] = (
            survived and device.running() == base)
    finally:
        device.forget()
        device.commit(0, original, timer)
        device.confirm(0)
    results["level"] = level
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--unix", action="append", default=[], metavar="PATH")
    parser.add_argument("--ssh", action="append", default=[], metavar="HOST[:PORT]")
    parser.add_argument("--user", help="user name for --ssh")
    parser.add_argument("--timer", type=int, default=4, help="revert timer used by the checks, in seconds")
    args = parser.parse_args()

    targets = [(path, lambda path=path: Session.unix(path)) for path in args.unix]
    for address in args.ssh:
        host, _, port = address.partition(":")
        targets.append((address, lambda host=host, port=int(port or 830): Session.ssh(host, port, args.user)))
    failed = False
    for name, connect in targets:
        results = check(name.replace("/", "_"), connect, args.timer)
        level = results.pop("level")
        print(f"{name}: level {level}")
        for label, passed in results.items():
            failed |= not passed
            print(f"  {'pass' if passed else 'FAIL'}  {label}")
    raise SystemExit(1 if failed or not targets else 0)


if __name__ == "__main__":
    main()
