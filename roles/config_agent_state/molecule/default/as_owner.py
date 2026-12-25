# SPDX-License-Identifier: GPL-3.0-or-later
"""Stands in for agent_state_python: runs the installed script with the scenario's own user as the
one owner it accepts for bot records. The script accepts root only, and a scenario must not need
root. That it really asks for root is tests/test_bot_records.py's."""

import os
import sys

if sys.argv[1] == "-c":  # the role's version check
    os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
sys.path.insert(0, os.path.dirname(sys.argv[1]))
import agent_state  # noqa: E402

agent_state.RECORD_OWNER = os.getuid()
raise SystemExit(agent_state.main(sys.argv[2:]))
