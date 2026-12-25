#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# The managed file's two writers, through the role's own tasks in a real ansible-playbook. It is
# here and not among the unit suites because ansible-test's unit environment has no modules.
# It works in a scratch directory and starts no container (.github/workflows/role-boot.yml runs it).
set -euo pipefail
cd "$(dirname "$0")"

log=$(mktemp)
python -B test_managed_handover.py -v 2>&1 | tee "$log"
skipped=$(grep -c '\.\.\. skipped' "$log" || true)
echo "handover tests skipped: $skipped (need 0)"
[ "$skipped" = 0 ] || { echo "::error::a handover test was skipped"; exit 1; }
