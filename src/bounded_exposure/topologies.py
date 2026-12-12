"""Topology builders: rings, grids and GraphML files such as the Internet Topology Zoo."""

from __future__ import annotations

import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Iterable

from .network import Topology

_GRAPHML = "{http://graphml.graphdrawing.org/xmlns}"


def ring(size: int, chords: Iterable[tuple[int, int]] = (), **options) -> Topology:
    """A ring of ``size`` routers named ``r0`` to ``r{size-1}``, with optional chords."""
    nodes = tuple(f"r{i}" for i in range(size))
    links = [(nodes[i], nodes[(i + 1) % size]) for i in range(size)]
    links += [(nodes[i], nodes[j]) for i, j in chords]
    return Topology(nodes, tuple(links), **options)


def grid(rows: int, columns: int, **options) -> Topology:
    """A ``rows`` by ``columns`` grid of routers named ``r{row}_{column}``."""
    name = lambda r, c: f"r{r}_{c}"
    nodes = tuple(name(r, c) for r in range(rows) for c in range(columns))
    links = [(name(r, c), name(r, c + 1)) for r in range(rows) for c in range(columns - 1)]
    links += [(name(r, c), name(r + 1, c)) for r in range(rows - 1) for c in range(columns)]
    return Topology(nodes, tuple(links), **options)


def from_graphml(path: str | Path, connected: bool = True, **options) -> Topology:
    """Read the routers and links of a GraphML file.

    Self-loops and parallel links are ignored. With ``connected`` (the default)
    only the largest connected component is kept, so that every slice has a
    path when no link has failed.
    """
    root = ElementTree.parse(path).getroot()
    graph = root.find(f"{_GRAPHML}graph")
    nodes = [f"n{node.get('id')}" for node in graph.findall(f"{_GRAPHML}node")]
    links = {
        tuple(sorted((f"n{edge.get('source')}", f"n{edge.get('target')}")))
        for edge in graph.findall(f"{_GRAPHML}edge")
        if edge.get("source") != edge.get("target")
    }
    if connected:
        adjacent: dict[str, set[str]] = {node: set() for node in nodes}
        for u, v in links:
            adjacent[u].add(v)
            adjacent[v].add(u)
        best: set[str] = set()
        seen: set[str] = set()
        for start in nodes:
            if start in seen:
                continue
            component, frontier = {start}, [start]
            while frontier:
                for neighbour in adjacent[frontier.pop()] - component:
                    component.add(neighbour)
                    frontier.append(neighbour)
            seen |= component
            if len(component) > len(best):
                best = component
        nodes = [node for node in nodes if node in best]
        links = {(u, v) for u, v in links if u in best}
    return Topology(tuple(nodes), tuple(sorted(links)), **options)
