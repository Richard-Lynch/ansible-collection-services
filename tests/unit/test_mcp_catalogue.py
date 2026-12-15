# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the reviewed MCP catalogue (plugins/filter/mcp_catalogue.py).

Every refusal has a near-miss that must pass: a validator that refuses everything passes every
refusal test.

Run: python -m pytest tests/unit -q (from the collection root)
"""

from __future__ import annotations

import copy
import os
import sys

import pytest
from ansible.errors import AnsibleFilterError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "plugins", "filter"))

from mcp_catalogue import mcp_catalogue_document  # noqa: E402

GOOD = [
    {
        "name": "context7",
        "transport": "http",
        "url": "https://mcp.context7.com/mcp",
        "tools_include": ["resolve-library-id", "query-docs"],
        "clients": ["coder", "default"],
        "destinations": ["mcp.context7.com"],
        "reviewed_by": "alice",
    },
    {
        "name": "github-ro",
        "transport": "http",
        "url": "https://api.githubcopilot.com/mcp/",
        "headers": {"Authorization": "Bearer ${MCP_GITHUB_RO_API_KEY}"},
        "env_names": ["MCP_GITHUB_RO_API_KEY"],
        "tools_include": ["get_file_contents"],
        "clients": ["coder"],
        "reviewed_by": "alice",
    },
    {
        "name": "fs-ro",
        "transport": "stdio",
        "command": "mcp-fs",
        "args": ["--read-only"],
        "env": {"ROOT_TOKEN": "${FS_TOKEN}"},
        "env_names": ["FS_TOKEN"],
        "tools_include": ["read"],
        "clients": ["coder"],
        "reviewed_by": "alice",
    },
]


def bad(mutate, clients=None):
    servers = copy.deepcopy(GOOD)
    mutate(servers)
    with pytest.raises(AnsibleFilterError):
        mcp_catalogue_document(servers, clients)


def test_good_document_shape():
    doc = mcp_catalogue_document(
        copy.deepcopy(GOOD), {"coder": ["context7", "github-ro", "context7"]}
    )
    assert doc["enabled"] == {"coder": ["context7", "github-ro"]}
    assert doc["servers"]["context7"]["config"] == {
        "url": "https://mcp.context7.com/mcp",
        "tools": {"include": ["resolve-library-id", "query-docs"]},
    }
    assert doc["servers"]["github-ro"]["config"]["headers"] == {
        "Authorization": "Bearer ${MCP_GITHUB_RO_API_KEY}"
    }
    assert doc["servers"]["fs-ro"]["config"]["command"] == "mcp-fs"


@pytest.mark.parametrize("reviewer", [None, "", "  ", "pending", "PENDING"])
def test_unreviewed_refused(reviewer):
    bad(lambda s: s[0].__setitem__("reviewed_by", reviewer))


def test_literal_credential_in_header_refused():
    bad(lambda s: s[1]["headers"].__setitem__("Authorization", "Bearer ghp_abc123"))


def test_unlisted_reference_refused():
    bad(lambda s: s[1].__setitem__("env_names", []))


def test_credential_in_url_refused():
    bad(lambda s: s[0].__setitem__("url", "https://x.example/mcp?token=abc"))


def test_literal_stdio_env_refused():
    bad(lambda s: s[2]["env"].__setitem__("ROOT_TOKEN", "hunter2"))


def test_missing_include_refused():
    bad(lambda s: s[0].pop("tools_include"))
    bad(lambda s: s[0].__setitem__("tools_include", []))


def test_transport_shape_refused():
    bad(lambda s: s[0].__setitem__("transport", "sse"))
    bad(lambda s: s[0].pop("url"))
    bad(lambda s: s[2].pop("command"))


def test_names_refused():
    bad(lambda s: s[0].__setitem__("name", "Context 7"))
    bad(lambda s: s.append(copy.deepcopy(s[0])))


def test_enablement_must_match_catalogue_and_clients():
    with pytest.raises(AnsibleFilterError):
        mcp_catalogue_document(copy.deepcopy(GOOD), {"coder": ["nope"]})
    with pytest.raises(AnsibleFilterError):
        mcp_catalogue_document(copy.deepcopy(GOOD), {"settings": ["context7"]})


def test_near_misses_pass():
    s = copy.deepcopy(GOOD)
    s[1]["headers"]["X-Api-Key"] = "${MCP_GITHUB_RO_API_KEY}"  # a bare reference is fine
    s[0]["reviewed_by"] = "pending review by alice"  # a sentence containing 'pending' is a name
    doc = mcp_catalogue_document(s, {})
    assert doc["enabled"] == {}


ELICITATION = {
    "enabled": True,
    "timeout": 30,
    "rules": [
        {"match": {"message": "Proceed?"}, "action": "accept", "content": {"ok": True}},
    ],
}


def test_entry_without_elicitation_renders_as_before():
    doc = mcp_catalogue_document(copy.deepcopy(GOOD), {})
    for server in doc["servers"].values():
        assert "elicitation" not in server["config"]
    assert doc["servers"]["fs-ro"]["config"] == {
        "command": "mcp-fs",
        "args": ["--read-only"],
        "env": {"ROOT_TOKEN": "${FS_TOKEN}"},
        "tools": {"include": ["read"]},
    }


def test_elicitation_passed_through_as_a_copy():
    s = copy.deepcopy(GOOD)
    s[0]["elicitation"] = copy.deepcopy(ELICITATION)
    doc = mcp_catalogue_document(s, {})
    assert doc["servers"]["context7"]["config"]["elicitation"] == ELICITATION
    # A deep copy: changing the caller's input afterwards does not reach the document.
    s[0]["elicitation"]["rules"][0]["action"] = "decline"
    assert doc["servers"]["context7"]["config"]["elicitation"]["rules"][0]["action"] == "accept"
    # The other entries are untouched.
    assert "elicitation" not in doc["servers"]["github-ro"]["config"]


@pytest.mark.parametrize(
    "block",
    [
        {},
        {"enabled": False},
        {"timeout": 0.5},
        {"rules": []},
        {"rules": [{"anything": "the client validates rule contents"}]},
    ],
)
def test_elicitation_near_misses_pass(block):
    s = copy.deepcopy(GOOD)
    s[2]["elicitation"] = block
    doc = mcp_catalogue_document(s, {})
    assert doc["servers"]["fs-ro"]["config"]["elicitation"] == block


@pytest.mark.parametrize(
    "block, message",
    [
        (None, "elicitation must be a mapping"),
        ([{"action": "accept"}], "elicitation must be a mapping"),
        ("accept", "elicitation must be a mapping"),
        (
            {"rules": {"action": "accept"}},
            "elicitation.rules must be a list of mappings",
        ),
        ({"rules": ["accept"]}, "elicitation.rules must be a list of mappings"),
        ({"rule": []}, "elicitation has unknown key(s) ['rule']"),
        ({"enabled": "yes"}, "elicitation.enabled must be true or false"),
        ({"timeout": 0}, "elicitation.timeout must be a finite number greater than 0"),
        ({"timeout": -5}, "elicitation.timeout must be a finite number greater than 0"),
        ({"timeout": "30"}, "elicitation.timeout must be a finite number greater than 0"),
        ({"timeout": True}, "elicitation.timeout must be a finite number greater than 0"),
        ({"timeout": float("nan")}, "elicitation.timeout must be a finite number greater than 0"),
        ({"timeout": float("inf")}, "elicitation.timeout must be a finite number greater than 0"),
    ],
)
def test_bad_elicitation_refused(block, message):
    s = copy.deepcopy(GOOD)
    s[0]["elicitation"] = block
    with pytest.raises(AnsibleFilterError) as err:
        mcp_catalogue_document(s, {})
    assert "context7" in str(err.value)
    assert message in str(err.value)


@pytest.mark.parametrize(
    "block",
    [
        {"rules": [{"answer": "${MCP_GITHUB_RO_API_KEY}"}]},
        {"rules": [{"match": {"message": ["x", "prefix ${HOME} suffix"]}}]},
        {"rules": [{"content": {"nested": {"deep": "${X}"}}}]},
    ],
)
def test_elicitation_reference_refused(block):
    s = copy.deepcopy(GOOD)
    s[0]["elicitation"] = block
    with pytest.raises(AnsibleFilterError) as err:
        mcp_catalogue_document(s, {})
    assert "context7" in str(err.value)
    assert "${...} reference" in str(err.value)
    assert "must not contain secrets" in str(err.value)


@pytest.mark.parametrize(
    "key",
    [
        "token",
        "Password",
        "client_secret",
        "api_key",
        "X-ApiKey",
        "BEARER",
        "credentials",
        "X-Api-Key",
        "api-key",
        "Authorization",
        "private_key",
        "Access-Key-Id",
        "passphrase",
    ],
)
def test_elicitation_credential_shaped_key_refused(key):
    s = copy.deepcopy(GOOD)
    # At depth: a rule's content mapping, not just the top level.
    s[0]["elicitation"] = {"rules": [{"action": "accept", "content": {key: "value"}}]}
    with pytest.raises(AnsibleFilterError) as err:
        mcp_catalogue_document(s, {})
    assert "credential-shaped key (not shown)" in str(err.value)
    assert key not in str(err.value)


def test_elicitation_approval_answers_pass():
    """Near-miss: ordinary approval answers and a lone dollar sign are not secrets."""
    s = copy.deepcopy(GOOD)
    block = {"rules": [{"match": {"message": "Costs $5. Proceed?"}, "answer": "ALLOW_ONCE"}]}
    s[0]["elicitation"] = block
    doc = mcp_catalogue_document(s, {})
    assert doc["servers"]["context7"]["config"]["elicitation"] == block


@pytest.mark.parametrize(
    "value",
    [
        "Bearer abc123def456",
        "Basic dXNlcjpwYXNzd29yZDEyMw==",
        "Basic dXNlcjpwYXNz",
        "Basic YTo=",
        "Basic Og==",
        "ghp_" + "A" * 36,
        "gho_" + "A" * 36,
        "ghu_" + "A" * 36,
        "ghs_" + "A" * 36,
        "ghr_" + "A" * 36,
        "github_pat_" + "A" * 22,
        "sk-" + "a" * 20,
        "AKIA" + "A" * 16,
        "xoxb-1234-5678",
        "xoxe-1234-5678",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln",
        "-----BEGIN RSA PRIVATE KEY-----\nMII...",
    ],
)
def test_elicitation_credential_shaped_value_refused(value):
    s = copy.deepcopy(GOOD)
    # Under an ordinary key, at depth, inside a list.
    s[0]["elicitation"] = {"rules": [{"action": "accept", "content": {"note": ["ok", value]}}]}
    with pytest.raises(AnsibleFilterError) as err:
        mcp_catalogue_document(s, {})
    assert "credential-shaped value" in str(err.value)
    assert value not in str(err.value)  # the value itself is never echoed


@pytest.mark.parametrize(
    "answer",
    [
        "ALLOW_ONCE",
        "ALLOW_ALWAYS",
        "DENY",
        "accept",
        "task-sk-1",
        "Ask the bearer later",
        "risk-assessment",
        "Basic plan only",
        "basic usage",
    ],
)
def test_elicitation_approval_answer_values_pass(answer):
    """Near-miss: approval answers and ordinary words are not credential-shaped."""
    s = copy.deepcopy(GOOD)
    block = {"rules": [{"match": {"tool": "deploy"}, "answer": answer}]}
    s[0]["elicitation"] = block
    doc = mcp_catalogue_document(s, {})
    assert doc["servers"]["context7"]["config"]["elicitation"] == block


@pytest.mark.parametrize(
    "secret",
    [
        "Bearer abc123def456",
        "Basic dXNlcjpwYXNzd29yZDEyMw==",
        "Basic dXNlcjpwYXNz",
        "Basic YTo=",
        "Basic Og==",
        "ghp_" + "B" * 36,
        "github_pat_" + "B" * 22,
        "sk-" + "b" * 20,
        "AKIA" + "B" * 16,
        "xoxp-1234-5678",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln",
        "${MCP_GITHUB_RO_API_KEY}",
    ],
)
@pytest.mark.parametrize("where", ["top", "deep"])
def test_credential_shaped_string_as_key_refused_and_not_echoed(secret, where):
    s = copy.deepcopy(GOOD)
    if where == "top":
        s[0]["elicitation"] = {secret: True}
    else:
        s[0]["elicitation"] = {"rules": [{"content": {secret: "ALLOW_ONCE"}}]}
    with pytest.raises(AnsibleFilterError) as err:
        mcp_catalogue_document(s, {})
    assert "credential-shaped key (not shown)" in str(err.value)
    assert secret not in str(err.value)
