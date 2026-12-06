"""Exact weighted site targets and reservation-safe command planning."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import floor
from uuid import UUID

type ConnectorKey = tuple[UUID, int]


@dataclass(frozen=True, slots=True)
class ConnectorPower:
    key: ConnectorKey
    connector_limit_w: int
    charger_limit_w: int
    weight: int = 0  # An inactive connector can retain a reservation but has no demand.
    target_w: int = 0
    applied_w: int = 0
    version: int = 0
    applied_version: int = 0


def _water_level(limit_w: int, bounds: list[tuple[Fraction, int]]) -> Fraction:
    """Find the normalized water level for bounds of (cap / weight, weight)."""
    available = Fraction(limit_w)
    total_weight = sum(weight for _, weight in bounds)
    level = Fraction(0)
    for ceiling, weight in sorted(bounds):
        step = (ceiling - level) * total_weight
        if available <= step:
            return level + available / total_weight
        available -= step
        total_weight -= weight
        level = ceiling
    return level


def weighted_targets(
    site_limit_w: int, connectors: Sequence[ConnectorPower]
) -> dict[ConnectorKey, int]:
    """Fill charger groups first to find their saturation levels, then fill the site."""
    groups: dict[UUID, list[ConnectorPower]] = defaultdict(list)
    for connector in connectors:
        if connector.weight:
            groups[connector.key[0]].append(connector)

    bounds: dict[ConnectorKey, Fraction] = {}
    charger_spare: dict[UUID, int] = {}
    for charger, group in groups.items():
        limit = group[0].charger_limit_w
        caps = [(Fraction(c.connector_limit_w, c.weight), c.weight) for c in group]
        level = _water_level(limit, caps)
        charger_spare[charger] = limit
        for (cap, _), connector in zip(caps, group, strict=True):
            bounds[connector.key] = min(cap, level)

    level = _water_level(site_limit_w, [(bounds[c.key], c.weight) for c in connectors if c.weight])
    exact = {c.key: min(level, bounds[c.key]) * c.weight for c in connectors if c.weight}
    targets = {c.key: 0 for c in connectors}
    site_spare = site_limit_w
    for key, share in exact.items():
        watts = floor(share)
        targets[key] = watts
        site_spare -= watts
        charger_spare[key[0]] -= watts

    # Largest remainder, with charger UUID then connector number as the tie-breaker.
    for key in sorted(exact, key=lambda key: (targets[key] - exact[key], key)):
        if site_spare == 0:
            break
        if exact[key] > targets[key] and charger_spare[key[0]] > 0:
            targets[key] += 1
            site_spare -= 1
            charger_spare[key[0]] -= 1
    return targets


def plan_commands(
    site_limit_w: int, connectors: Sequence[ConnectorPower]
) -> list[tuple[ConnectorPower, int]]:
    """Plan decreases first, spending only power not already applied or outstanding."""
    desired = weighted_targets(site_limit_w, connectors)
    reserved: dict[UUID, int] = defaultdict(int)
    for connector in connectors:
        reserved[connector.key[0]] += max(connector.target_w, connector.applied_w)
    site_spare = site_limit_w - sum(reserved.values())

    decreases: list[tuple[ConnectorPower, int]] = []
    increases: list[tuple[ConnectorPower, int]] = []
    for connector in sorted(connectors, key=lambda c: c.key):
        if connector.version != connector.applied_version:
            continue
        charger = connector.key[0]
        target = desired[connector.key]
        if target < connector.applied_w:
            decreases.append((connector, target))
        else:
            extra = min(
                target - connector.applied_w,
                site_spare,
                connector.charger_limit_w - reserved[charger],
            )
            if extra > 0:
                increases.append((connector, connector.applied_w + extra))
                site_spare -= extra
                reserved[charger] += extra
    return decreases + increases
