# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for service_hosting's egress grants and app bridges (plugins/filter/hosting.py).

Every refusal has a near-miss that must pass: a validator that refuses everything passes every
refusal test.

Run: python -m pytest tests/unit -q (from the collection root)
"""

from __future__ import annotations

import copy
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "plugins", "filter"))

from hosting import (  # noqa: E402
    BRIDGE_MAX,
    hosting_app_bridge,
    hosting_compose,
    hosting_egress_cidr,
    hosting_egress_rules,
)

TIERS = {
    "dev": {
        "suffix": "dev.example.test",
        "entrypoint_port": 8080,
        "network": "hosting_dev",
        "bridge": "hst-dev",
        "root": "/srv/apps/dev",
    },
    "prod": {
        "suffix": "apps.example.test",
        "entrypoint_port": 8081,
        "network": "hosting_prod",
        "bridge": "hst-prod",
        "root": "/srv/apps/prod",
    },
}

FLAT = {
    "app": "console",
    "service": "api",
    "tier": "prod",
    "subnet": "203.0.113.0/28",
    "address": "203.0.113.2",
    "cidr": "198.51.100.9/32",
    "ports": [7443, 7444],
}

MULTI = {
    "app": "dynamic-mcp",
    "service": "api",
    "tier": "prod",
    "subnet": "203.0.113.16/28",
    "address": "203.0.113.18",
    "destinations": [
        {"cidr": "198.51.100.9/32", "ports": [7443]},
        {"cidr": "198.51.100.10/32", "ports": [4000], "proto": "tcp"},
    ],
}

# Two names longer than fits beside the prefix whose sha256 share the first nine hex digits.
COLLIDING = ("collide-app-165977", "collide-app-331644")


def _grant(**kw):
    g = copy.deepcopy(FLAT)
    for k, v in kw.items():
        if v is None:
            g.pop(k, None)
        else:
            g[k] = v
    return g


def _refused(grants, expect):
    with pytest.raises(ValueError) as exc:
        hosting_egress_rules(grants, TIERS)
    assert expect in str(exc.value), str(exc.value)


# --- the bridge name ------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["console", "hello", "abcdefghi", "a-b-c-d-e"])
def test_a_name_that_fits_keeps_its_literal_bridge(name):
    assert hosting_app_bridge(name) == "hst-a-" + name
    assert len(hosting_app_bridge(name)) <= BRIDGE_MAX


def test_a_nine_character_name_is_the_longest_literal_bridge():
    assert hosting_app_bridge("abcdefghi") == "hst-a-abcdefghi"
    assert hosting_app_bridge("abcdefghij").startswith("hst-h-")


@pytest.mark.parametrize("name", ["dynamic-mcp", "abcdefghij", "a" * 30])
def test_a_long_name_gets_a_stable_hashed_bridge_that_fits(name):
    bridge = hosting_app_bridge(name)
    assert bridge == hosting_app_bridge(name)
    assert bridge.startswith("hst-h-")
    assert len(bridge) == BRIDGE_MAX


def test_dynamic_mcp_bridge_is_pinned():
    # A change to the hash would move every long-named app to a new bridge (a recreated network
    # and a firewall rule on a name nothing uses), so the exact value is part of the contract.
    assert hosting_app_bridge("dynamic-mcp") == "hst-h-b6f598ab2"


def test_a_hashed_bridge_can_never_equal_a_literal_one():
    # A nine-character app named exactly like a long name's digest keeps hst-a-; the hashed form
    # is hst-h-, so the two cannot meet.
    digest = hosting_app_bridge("dynamic-mcp")[len("hst-h-") :]
    assert hosting_app_bridge(digest) == "hst-a-" + digest
    assert hosting_app_bridge(digest) != hosting_app_bridge("dynamic-mcp")


def test_the_collision_fixture_really_collides():
    assert hosting_app_bridge(COLLIDING[0]) == hosting_app_bridge(COLLIDING[1])


def test_two_long_names_on_one_bridge_are_refused():
    a = _grant(app=COLLIDING[0])
    b = _grant(app=COLLIDING[1], subnet="203.0.113.16/28", address="203.0.113.18")
    _refused([a, b], "both make bridge")


def test_the_same_app_on_two_tiers_is_refused():
    # The bridge is named after the app alone, so two tiers' networks would ask for one bridge.
    _refused([_grant(tier="dev"), _grant()], "holds grants on ONE tier")


def test_one_app_per_tier_on_two_tiers_is_accepted():
    other = _grant(app="other", tier="dev", subnet="203.0.113.16/28", address="203.0.113.18")
    rules = hosting_egress_rules([other, _grant()], TIERS)
    assert {(r["app"], r["tier"], r["bridge"]) for r in rules} == {
        ("other", "dev", "hst-a-other"),
        ("console", "prod", "hst-a-console"),
    }


def test_a_long_name_holds_a_grant():
    rules = hosting_egress_rules([_grant(app="dynamic-mcp")], TIERS)
    assert {r["bridge"] for r in rules} == {"hst-h-b6f598ab2"}


def test_a_bridge_that_is_a_tier_bridge_is_refused():
    tiers = copy.deepcopy(TIERS)
    tiers["dev"]["bridge"] = "hst-a-console"
    with pytest.raises(ValueError, match="a tier's bridge"):
        hosting_egress_rules([_grant()], tiers)


# --- the single-destination form is unchanged -----------------------------------------------


def test_the_flat_form_gives_exactly_the_rules_it_always_did():
    assert hosting_egress_rules([FLAT], TIERS) == [
        {
            "app": "console",
            "service": "api",
            "tier": "prod",
            "bridge": "hst-a-console",
            "subnet": "203.0.113.0/28",
            "ip_range": "203.0.113.8/29",
            "source": "203.0.113.2",
            "cidr": "198.51.100.9/32",
            "port": port,
            "proto": "tcp",
        }
        for port in (7443, 7444)
    ]


def test_the_flat_form_and_one_destination_give_the_same_rules():
    one = _grant(
        cidr=None,
        ports=None,
        destinations=[{"cidr": "198.51.100.9/32", "ports": [7443, 7444]}],
    )
    assert hosting_egress_rules([one], TIERS) == hosting_egress_rules([FLAT], TIERS)


@pytest.mark.parametrize(
    "extra",
    [
        {"comment": "kept as before: an extra key on a single-destination grant"},
        {"cidr": "198.51.100.5/24"},
        {"cidr": "198.51.100.0/255.255.255.0"},
        {"ports": ["7000:7010"]},
        {"ports": "8080"},
        {"proto": "TCP"},
    ],
)
def test_a_legacy_grant_that_rendered_before_renders_exactly_as_before(extra):
    # 2.2.1 copied cidr, port and proto into the rule untouched and ignored any other key; that
    # stays so, so a grant written for it renders the same firewall script.
    g = _grant(**extra)
    ports = g["ports"] if isinstance(g["ports"], list) else [g["ports"]]
    assert hosting_egress_rules([g], TIERS) == [
        {
            "app": "console",
            "service": "api",
            "tier": "prod",
            "bridge": "hst-a-console",
            "subnet": "203.0.113.0/28",
            "ip_range": "203.0.113.8/29",
            "source": "203.0.113.2",
            "cidr": g["cidr"],
            "port": port,
            "proto": g.get("proto", "tcp"),
        }
        for port in ports
    ]


@pytest.mark.parametrize(
    "cidr, printed",
    [
        ("198.51.100.9/32", "198.51.100.9/32"),
        ("198.51.100.9", "198.51.100.9/32"),
        ("198.51.100.5/24", "198.51.100.0/24"),
        ("198.51.100.0/255.255.255.0", "198.51.100.0/24"),
    ],
)
def test_the_gate_compares_a_destination_as_iptables_prints_it(cidr, printed):
    assert hosting_egress_cidr(cidr) == printed


def test_a_scalar_port_and_udp_still_work_in_the_flat_form():
    rules = hosting_egress_rules([_grant(ports=53, proto="udp")], TIERS)
    assert [(r["port"], r["proto"]) for r in rules] == [(53, "udp")]


# --- several destinations -------------------------------------------------------------------


def test_several_destinations_expand_in_order_with_one_bridge_and_source():
    rules = hosting_egress_rules([MULTI], TIERS)
    assert [(r["cidr"], r["port"], r["proto"]) for r in rules] == [
        ("198.51.100.9/32", 7443, "tcp"),
        ("198.51.100.10/32", 4000, "tcp"),
    ]
    assert {(r["bridge"], r["source"], r["subnet"], r["ip_range"]) for r in rules} == {
        ("hst-h-b6f598ab2", "203.0.113.18", "203.0.113.16/28", "203.0.113.24/29")
    }


def test_compose_pins_the_service_once_for_a_multi_destination_grant():
    app = {
        "name": "dynamic-mcp",
        "tier": "prod",
        "port": 80,
        "service": "web",
        "compose": {
            "services": {
                "web": {"image": "nginx:1.27-alpine"},
                "api": {"image": "nginx:1.27-alpine"},
            }
        },
    }
    out = hosting_compose(
        app, "prod", TIERS, {"image_allowlist": ["nginx:"], "egress_grants": [MULTI]}
    )
    net = out["networks"]["default"]
    assert net["driver_opts"] == {"com.docker.network.bridge.name": "hst-h-b6f598ab2"}
    assert net["ipam"] == {"config": [{"subnet": "203.0.113.16/28", "ip_range": "203.0.113.24/29"}]}
    assert out["services"]["api"]["networks"]["default"] == {"ipv4_address": "203.0.113.18"}


# --- refusals -------------------------------------------------------------------------------


def test_both_forms_are_refused():
    _refused(
        [_grant(destinations=[{"cidr": "198.51.100.10/32", "ports": [4000]}])],
        "both destinations and top-level cidr, ports",
    )


def test_a_top_level_proto_beside_destinations_is_refused():
    g = copy.deepcopy(MULTI)
    g["proto"] = "udp"
    _refused([g], "both destinations and top-level proto")


def test_neither_form_is_refused():
    _refused([_grant(cidr=None, ports=None)], "lacks cidr, ports")


@pytest.mark.parametrize("dests", [[], None, {}, "198.51.100.9/32"])
def test_an_empty_or_malformed_destinations_is_refused(dests):
    g = copy.deepcopy(MULTI)
    g["destinations"] = dests
    _refused([g], "destinations must be a non-empty list")


@pytest.mark.parametrize(
    "dest, expect",
    [
        ({"ports": [4000]}, "lacks cidr"),
        ({"cidr": "198.51.100.10/32"}, "lacks ports"),
        (
            {"cidr": "198.51.100.10/32", "ports": [4000], "port": 1},
            "unknown key(s) port",
        ),
        ({"cidr": "0.0.0.0/0", "ports": [4000]}, "is every address"),
        ({"cidr": "198.51.100.10/0", "ports": [4000]}, "is every address"),
        ({"cidr": "not-an-address", "ports": [4000]}, "cidr"),
        ({"cidr": "2001:db8::/64", "ports": [4000]}, "not IPv4"),
        ({"cidr": "198.51.100.10/32", "ports": [0]}, "is not a port"),
        ({"cidr": "198.51.100.10/32", "ports": [65536]}, "is not a port"),
        ({"cidr": "198.51.100.10/32", "ports": ["4000-4010"]}, "is not a port"),
        ({"cidr": "198.51.100.10/32", "ports": ["4010:4000"]}, "is not a port"),
        ({"cidr": "198.51.100.10/32", "ports": [True]}, "is not a port"),
        (
            {"cidr": "198.51.100.10/32", "ports": [4000], "proto": "icmp"},
            "proto 'icmp'",
        ),
        ("198.51.100.10/32", "is not a mapping"),
    ],
)
def test_a_bad_destination_is_refused(dest, expect):
    g = copy.deepcopy(MULTI)
    g["destinations"] = [MULTI["destinations"][0], dest]
    _refused([g], expect)


def test_the_same_destination_twice_is_refused():
    g = copy.deepcopy(MULTI)
    g["destinations"] = [
        {"cidr": "198.51.100.9/32", "ports": [7443]},
        {"cidr": "198.51.100.9/32", "ports": [7443]},
    ]
    _refused([g], "listed twice")


def test_a_second_grant_for_the_same_app_and_tier_is_refused():
    _refused([FLAT, _grant(cidr="198.51.100.10/32")], "one grant per app and tier")


def test_a_legacy_grant_to_everything_is_refused():
    _refused([_grant(cidr="0.0.0.0/0")], "is every address")


def test_a_misspelt_destinations_is_not_a_grant_with_no_destination():
    # Extra keys are ignored on the single-destination form (as before), so a grant whose only
    # destination is under a misspelt key has no destination at all, and is refused for that.
    g = _grant(cidr=None, ports=None, destination=[{"cidr": "198.51.100.10/32", "ports": [4000]}])
    _refused([g], "lacks cidr, ports")


def test_a_destination_with_host_bits_or_a_netmask_is_accepted():
    g = copy.deepcopy(MULTI)
    g["destinations"] = [
        {"cidr": "198.51.100.5/24", "ports": [4000]},
        {"cidr": "192.0.2.0/255.255.255.0", "ports": ["7000:7010"], "proto": "UDP"},
    ]
    rules = hosting_egress_rules([g], TIERS)
    assert [(r["cidr"], r["port"], r["proto"]) for r in rules] == [
        ("198.51.100.5/24", 4000, "tcp"),
        ("192.0.2.0/255.255.255.0", "7000:7010", "UDP"),
    ]


def test_a_refused_grant_is_never_partly_applied():
    with pytest.raises(ValueError):
        hosting_egress_rules(
            [
                FLAT,
                _grant(
                    app="other",
                    subnet="203.0.113.16/28",
                    address="203.0.113.18",
                    ports=[0],
                ),
            ],
            TIERS,
        )
