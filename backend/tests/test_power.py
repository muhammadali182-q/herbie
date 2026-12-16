"""Exercise weighted filling and the reservation invariant without infrastructure."""

from dataclasses import replace
from random import Random
from uuid import UUID

from herbie.domain.power import ConnectorPower, plan_commands, weighted_targets

A = UUID(int=1)
B = UUID(int=2)


def test_weighted_targets_freeze_connector_and_charger_caps_before_rounding_site() -> None:
    fleet = [
        ConnectorPower((A, 1), 1, 7, weight=1),
        ConnectorPower((A, 2), 100, 7, weight=3),
        ConnectorPower((B, 1), 100, 100, weight=1),
        ConnectorPower((B, 2), 100, 100, weight=1),
        ConnectorPower((B, 3), 100, 100),
    ]

    expected = {(A, 1): 1, (A, 2): 6, (B, 1): 4, (B, 2): 3, (B, 3): 0}
    assert weighted_targets(14, fleet) == expected
    assert weighted_targets(14, fleet[::-1]) == expected


def test_weighted_targets_redistribute_rounding_without_exceeding_charger_cap() -> None:
    fleet = [
        ConnectorPower((charger, connector), 10, 1, weight=1)
        for charger in (A, B)
        for connector in (1, 2)
    ]

    assert weighted_targets(2, fleet) == {(A, 1): 1, (A, 2): 0, (B, 1): 1, (B, 2): 0}
    assert weighted_targets(3, fleet) == weighted_targets(2, fleet)


def test_generated_targets_are_deterministic_feasible_and_work_conserving() -> None:
    rng = Random(3006)
    for _ in range(160):
        site = rng.randint(1, 80)
        charger_limits = {UUID(int=i): rng.randint(1, 50) for i in range(rng.randint(1, 5))}
        fleet = [
            ConnectorPower((charger, connector), rng.randint(1, 30), limit, rng.randint(0, 15))
            for charger, limit in charger_limits.items()
            for connector in range(1, rng.randint(2, 8))
        ]

        targets = weighted_targets(site, fleet)
        rng.shuffle(fleet)
        assert weighted_targets(site, fleet) == targets
        for c in fleet:
            assert 0 <= targets[c.key] <= (c.connector_limit_w if c.weight else 0)
        for charger, limit in charger_limits.items():
            assert sum(targets[c.key] for c in fleet if c.key[0] == charger) <= limit
        demand = sum(
            min(limit, sum(c.connector_limit_w for c in fleet if c.key[0] == charger and c.weight))
            for charger, limit in charger_limits.items()
        )
        assert sum(targets.values()) == min(site, demand)


def test_planner_spends_only_spare_watts_then_waits_for_acknowledged_release() -> None:
    first = ConnectorPower((A, 1), 10, 10, target_w=8, applied_w=8, version=1, applied_version=1)
    second = ConnectorPower((B, 1), 10, 10, weight=1)

    assert plan_commands(10, [second, first]) == [(first, 0), (second, 2)]

    draining = replace(first, target_w=0, version=2)
    raised = replace(second, target_w=2, applied_w=2, version=1, applied_version=1)
    assert plan_commands(10, [draining, raised]) == []

    released = replace(draining, applied_w=0, applied_version=2)
    assert plan_commands(10, [released, raised]) == [(raised, 10)]


def test_generated_replans_never_overbook_unacknowledged_watts() -> None:
    rng = Random(3009)
    site = 31
    fleet = [
        ConnectorPower((charger, connector), 13, 18)
        for charger in (A, B)
        for connector in range(1, 5)
    ]
    for _ in range(160):
        fleet = [replace(c, weight=rng.randrange(5)) for c in fleet]
        plan = plan_commands(site, fleet)
        changes = {c.key: target for c, target in plan}
        assert len(changes) == len(plan)
        assert [target > c.applied_w for c, target in plan] == sorted(
            target > c.applied_w for c, target in plan
        )
        for c, _ in plan:
            assert c.version == c.applied_version
        fleet = [
            replace(c, target_w=changes[c.key], version=c.version + 1) if c.key in changes else c
            for c in fleet
        ]
        reservations = {c.key: max(c.target_w, c.applied_w) for c in fleet}
        assert all(reservations[c.key] <= c.connector_limit_w for c in fleet)
        assert sum(reservations.values()) <= site
        for charger in (A, B):
            assert sum(watts for key, watts in reservations.items() if key[0] == charger) <= 18

        # Only confirmed commands update applied state; skipping an ACK retains both limits.
        fleet = [
            replace(c, applied_w=c.target_w, applied_version=c.version)
            if c.version != c.applied_version and rng.randrange(3) == 0
            else c
            for c in fleet
        ]
