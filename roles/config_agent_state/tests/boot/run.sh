#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# The backup's tests with two real users: a root backup against a database another user is writing.
# The unit suites run as one ordinary user, so they skip these (.github/workflows/role-boot.yml
# runs this one, on a runner with sudo).
set -euo pipefail
cd "$(dirname "$0")/.."

log=$(mktemp)
sudo "$(command -v python)" -B test_bot_records.py -v TwoUsers 2>&1 | tee "$log"
ran=$(grep -c '\.\.\. ok$' "$log" || true)
echo "two-user tests passed: $ran (need 2)"
[ "$ran" = 2 ] || { echo "::error::a two-user test was skipped"; exit 1; }
