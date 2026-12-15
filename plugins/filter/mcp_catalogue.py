# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright: (c) 2026, Richard Lynch
# GNU General Public License v3.0+ (see https://www.gnu.org/licenses/gpl-3.0.txt)
"""The reviewed MCP catalogue (the filter behind the config_mcp_servers role).

`mcp_catalogue_document(servers, clients)` validates the catalogue the caller declares and
returns the document its consumers (a settings service, a probe) read (`mcp-catalogue.json`):

    {"servers": {name: {"transport", "config", "clients", "env_names", "destinations",
                        "reviewed_by", "tools_include"}},
     "enabled": {client: [names]}}

`config` is the exact block a Hermes client renders under `mcp_servers.<name>`, so what the
service enables is what the reviewer read. The refusals are the ways a catalogue reads as
reviewed and is not:

  * an entry with no reviewer, or `reviewed_by: pending` (how a proposed entry arrives -- a
    human must name themselves before it can converge);
  * a literal credential in a header or env value: only `${NAME}` references are allowed, and
    every name referenced must be listed in `env_names` (so enable_mcp can check it is placed);
  * an http transport without a URL, a stdio one without a command, an unknown transport;
  * no `tools_include` (an absent include is "every tool the server offers", which nobody reviewed);
  * a declared enablement naming a server the catalogue lacks, or a client the entry does not allow.

An entry may also carry an optional `elicitation` mapping, copied as-is into
`config["elicitation"]` (how the client answers the server's elicitation requests). Its
shape is checked here: a mapping whose keys are `enabled` (a bool), `timeout` (a number > 0) and
`rules` (a list of mappings). What a rule says is the client's to validate, so the catalogue stays
decoupled from that schema. Elicitation rules must not contain secrets: a `${...}` reference
anywhere in the block (it is not env-expanded), a credential-shaped key at any depth (compared
with only its letters and digits: apikey, token, password, secret, authorization, ...) and a
credential-shaped string key or value (Bearer, Basic, gh?_, github_pat_, sk-, AKIA, xox?-, a JWT, a
PEM private key) are refused, and a refusal never echoes what it refused. An entry without it
renders exactly as before.
"""

from __future__ import annotations

import base64
import binascii
import copy
import math
import re
from typing import Any

try:
    from ansible.errors import AnsibleFilterError
except ImportError:  # unit tests without ansible on the path

    class AnsibleFilterError(Exception):  # type: ignore[no-redef]
        pass


NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,40}$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
REF_RE = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")
TRANSPORTS = ("http", "stdio")
ELICITATION_KEYS = ("enabled", "timeout", "rules")
# Elicitation rules carry approval answers (ALLOW_ONCE and the like), never secrets. A key is
# credential-shaped when, lower-cased with everything but letters and digits removed, it contains
# one of these words (so X-Api-Key, api-key and API_KEY all read "apikey").
SECRET_KEY_WORDS = (
    "apikey",
    "token",
    "password",
    "passwd",
    "passphrase",
    "secret",
    "bearer",
    "credential",
    "authorization",
    "privatekey",
    "accesskey",
)
# String values with a recognisable credential shape, at any depth.
SECRET_VALUE_RES = (
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{8,}"),
    re.compile(r"(?i)\bbasic\s+[A-Za-z0-9+/]{16,}={0,2}"),
    re.compile(r"(?<![A-Za-z0-9_-])gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_-])github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}"),
    re.compile(r"(?<![A-Za-z0-9_-])xox[a-z]-[A-Za-z0-9-]{6,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\."),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
)


# A Basic credential of any length: the token after "Basic" decodes (strict base64) to user:pass.
BASIC_RE = re.compile(r"(?i)\bbasic\s+([A-Za-z0-9+/]{2,}={0,2})(?![A-Za-z0-9+/=])")


def _credential_shaped(text: str) -> bool:
    if any(r.search(text) for r in SECRET_VALUE_RES):
        return True
    for token in BASIC_RE.findall(text):
        try:
            if b":" in base64.b64decode(token, validate=True):
                return True
        except (binascii.Error, ValueError):
            continue
    return False


def _fail(msg: str) -> None:
    raise AnsibleFilterError(f"mcp_catalogue: {msg}")


def _only_refs(name: str, where: str, value: Any, env_names: list[str]) -> None:
    if not isinstance(value, str):
        _fail(f"{name}: {where} must be a string")
    refs = REF_RE.findall(value)
    rest = REF_RE.sub("", value)
    # Only a scheme word may surround a reference ("Bearer ${X}"); anything else is a literal value.
    if rest.strip() not in ("", "Bearer", "Token", "Basic"):
        _fail(
            f"{name}: {where} carries a literal value; only ${{NAME}} references are allowed "
            "(the value lives in the client's .env, placed by a converge from the secret store)"
        )
    for ref in refs:
        if ref not in env_names:
            _fail(f"{name}: {where} references ${{{ref}}}, which is not listed in env_names")


def _elicitation(name: str, value: Any) -> dict:
    """Check the shape of an entry's `elicitation` block and return a deep copy of it."""
    if not isinstance(value, dict):
        _fail(f"{name}: elicitation must be a mapping")
    # The secret walk runs first, so no later message (the unknown-key list) can echo a secret key.
    _no_secrets_in_elicitation(name, value, "elicitation")
    unknown = sorted(str(k) for k in value if k not in ELICITATION_KEYS)
    if unknown:
        _fail(
            f"{name}: elicitation has unknown key(s) {unknown}; allowed: {list(ELICITATION_KEYS)}"
        )
    if "enabled" in value and not isinstance(value["enabled"], bool):
        _fail(f"{name}: elicitation.enabled must be true or false")
    if "timeout" in value:
        timeout = value["timeout"]
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            _fail(f"{name}: elicitation.timeout must be a finite number greater than 0")
    if "rules" in value:
        rules = value["rules"]
        if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):
            _fail(f"{name}: elicitation.rules must be a list of mappings")
    return copy.deepcopy(value)


def _no_secrets_in_elicitation(name: str, value: Any, where: str) -> None:
    """Elicitation rules must not contain secrets. Refuse, at any depth: a ${...} reference (the
    block is not env-expanded, so one would be a mistake), a credential-shaped key, and a string
    value with a recognisable credential shape. A refused key or value is never echoed: the message
    names its position only."""
    if isinstance(value, str):
        if "${" in value:
            _fail(
                f"{name}: {where} contains a ${{...}} reference; elicitation is not env-expanded "
                "and elicitation rules must not contain secrets"
            )
        if _credential_shaped(value):
            _fail(
                f"{name}: {where} holds a credential-shaped value (not shown); elicitation rules "
                "must not contain secrets"
            )
    elif isinstance(value, dict):
        for k, v in value.items():
            key = str(k)
            # Neither the key nor the value is ever echoed: a refused key may itself be a secret.
            if "${" in key or _credential_shaped(key):
                _fail(
                    f"{name}: {where} has a credential-shaped key (not shown); elicitation rules "
                    "must not contain secrets"
                )
            norm = re.sub(r"[^a-z0-9]", "", key.lower())
            if any(word in norm for word in SECRET_KEY_WORDS):
                _fail(
                    f"{name}: {where} has a credential-shaped key (not shown); elicitation rules "
                    "must not contain secrets"
                )
            # The key passed both checks, so naming it in a deeper refusal's path is safe.
            _no_secrets_in_elicitation(name, v, f"{where}.{key}")
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            _no_secrets_in_elicitation(name, v, f"{where}[{i}]")


def mcp_catalogue_document(servers: Any, clients: Any = None) -> dict:
    if not isinstance(servers, list) or not servers:
        _fail("the catalogue must be a non-empty list of servers")
    out: dict = {}
    for i, s in enumerate(servers):
        if not isinstance(s, dict):
            _fail(f"entry {i} is not a mapping")
        name = s.get("name")
        if not isinstance(name, str) or not NAME_RE.match(name):
            _fail(f"entry {i}: name {name!r} is not a catalogue name ([a-z][a-z0-9_-]*)")
        if name in out:
            _fail(f"{name} is declared twice")
        reviewer = s.get("reviewed_by")
        if (
            not isinstance(reviewer, str)
            or not reviewer.strip()
            or reviewer.strip().lower() == "pending"
        ):
            _fail(
                f"{name}: reviewed_by is {reviewer!r}; a human reviews the entry and names themselves"
            )
        env_names = s.get("env_names", [])
        if not isinstance(env_names, list) or not all(
            isinstance(n, str) and ENV_NAME_RE.match(n) for n in env_names
        ):
            _fail(f"{name}: env_names must be a list of UPPER_SNAKE names")
        transport = s.get("transport")
        if transport not in TRANSPORTS:
            _fail(f"{name}: transport {transport!r} is not one of {TRANSPORTS}")
        config: dict = {}
        if transport == "http":
            url = s.get("url")
            if not isinstance(url, str) or not re.match(r"^https?://[^\s/]+", url):
                _fail(f"{name}: an http server needs a url")
            if REF_RE.search(url) or re.search(r"[?&](key|token|api_key)=", url, re.I):
                _fail(f"{name}: the url must not carry a credential")
            config["url"] = url
            headers = s.get("headers", {})
            if not isinstance(headers, dict):
                _fail(f"{name}: headers must be a mapping")
            for h, v in headers.items():
                _only_refs(name, f"header {h}", v, env_names)
            if headers:
                config["headers"] = dict(headers)
        else:
            command = s.get("command")
            if not isinstance(command, str) or not command:
                _fail(f"{name}: a stdio server needs a command")
            args = s.get("args", [])
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                _fail(f"{name}: args must be a list of strings")
            config["command"] = command
            if args:
                config["args"] = list(args)
            env = s.get("env", {})
            if not isinstance(env, dict):
                _fail(f"{name}: env must be a mapping")
            for k, v in env.items():
                _only_refs(name, f"env {k}", v, env_names)
            if env:
                config["env"] = dict(env)
        include = s.get("tools_include")
        if (
            not isinstance(include, list)
            or not include
            or not all(isinstance(t, str) and t for t in include)
        ):
            _fail(
                f"{name}: tools_include must list the reviewed tools (an absent include loads every tool)"
            )
        config["tools"] = {"include": list(include)}
        if "elicitation" in s:
            config["elicitation"] = _elicitation(name, s["elicitation"])
        allowed = s.get("clients")
        if (
            not isinstance(allowed, list)
            or not allowed
            or not all(isinstance(c, str) and NAME_RE.match(c) for c in allowed)
        ):
            _fail(f"{name}: clients must list the profiles that may enable it")
        out[name] = {
            "transport": transport,
            "config": config,
            "clients": list(allowed),
            "env_names": list(env_names),
            "destinations": list(s.get("destinations", [])),
            "reviewed_by": reviewer.strip(),
        }
    enabled: dict = {}
    for client, names in (clients or {}).items():
        if not isinstance(names, list):
            _fail(f"enabled.{client} must be a list")
        for n in names:
            if n not in out:
                _fail(f"enabled.{client} names {n}, which is not in the catalogue")
            if client not in out[n]["clients"]:
                _fail(
                    f"enabled.{client} names {n}, which is catalogued only for {out[n]['clients']}"
                )
        enabled[client] = sorted(set(names))
    return {"servers": out, "enabled": enabled}


class FilterModule:
    def filters(self):
        return {"mcp_catalogue_document": mcp_catalogue_document}
