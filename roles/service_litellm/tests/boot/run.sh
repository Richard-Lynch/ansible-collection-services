#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Boot test for this role: cleanup, converge, converge again (must change nothing), verify,
# cleanup. Run from this directory with the collection and its dependencies on
# ANSIBLE_COLLECTIONS_PATH (.github/workflows/role-boot.yml runs every roles/*/tests/boot/run.sh).
# The final cleanup runs even when a step failed.
set -euo pipefail
cd "$(dirname "$0")"

cleanup() { ansible-playbook -i inventory.yml cleanup.yml || true; }
trap cleanup EXIT

ansible-playbook -i inventory.yml cleanup.yml
ansible-playbook -i inventory.yml converge.yml

log=$(mktemp)
ANSIBLE_FORCE_COLOR=0 ansible-playbook -i inventory.yml converge.yml > "$log"
cat "$log"
n=$(grep -cE '^localhost +: ok=[0-9]+ +changed=0 +unreachable=0 +failed=0' "$log" || true)
echo "second converge reporting changed=0: $n (need 1)"
if [ "$n" != 1 ]; then
    echo "::error::the second converge changed something; it must be idempotent"
    exit 1
fi

ansible-playbook -i inventory.yml verify.yml
