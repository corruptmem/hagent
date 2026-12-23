---
id: TASK-210.40
title: 'Machine egress: a setting for more refused networks'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-11 16:30'
updated_date: '2026-12-12 07:08'
labels:
  - machine
  - security
dependencies: []
parent_task_id: TASK-210
type: feature
ordinal: 338000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The egress proxy refuses private addresses and the networks on the interfaces of the sandbox host. It does not know the public address of the home router, other IPv6 networks of the home, or an own NAT64 prefix of the home. A listed name with such an address can reach a service of the home. Add one setting with more networks to refuse, for all machine agents. Found in the build and the review of TASK-210.39.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The operator sets a list of networks, and the proxy refuses each address in them, also for open connections after a change (test)
- [x] #2 An IP literal in the list of an agent still permits its one address
- [x] #3 The documents tell the operator which networks to add
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. common/egress_hosts.py: parse_networks (strict CIDR, canonical form, no duplicates, at most 1000 entries).
2. Settings: harness setting machine.egress_refused_networks (operator only, default empty), accessor that parses the stored list.
3. Egress: a callable for the refused networks of the setting. Each check reads it. The 503 rule stays on the host networks alone. refuse_again() checks each open flow again and bumps the generation.
4. app.py: a settings listener calls refuse_again() on a change.
5. Frontend: a Network page of the machine agent type with one text field.
6. Docs: design 10.2, 10.5, 10.6, deploy/machine/README.md, docs/api.md, changes/TASK-210.40.md.
7. Tests: unit tests for each rule, a real Incus test on the hagent VM.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Build (branch egress-nets):
- Added the harness setting machine.egress_refused_networks: a list of IPv4 and IPv6 networks in CIDR form, default empty, operator only. A save writes the canonical form. A bad network, host bits set, a network twice and more than 1000 networks are errors (common/egress_hosts.parse_networks).
- The egress proxy reads the setting at each check, after the DNS answer. The 503 rule before the first answer of Incus stays on the host networks alone.
- A listed IP literal still opens its one address, also for a name that resolves to it. On a port of hagent the literal opens nothing (TASK-210.6).
- A settings change calls Egress.refuse_again: it closes each open flow of each agent to a refused address, and a flow during its connect checks again after it. A refusal after the connect now has the result address, not not_listed.
- IPv6 forms of an IPv4 address with a standard prefix were already not public. Unit tests prove the refusal. An own NAT64 prefix needs its own entry; the docs say how to find it (dig AAAA ipv4only.arpa).
- UI: Settings, Machine agents, Network: one text field, one network on each line.
- Docs: design-machine 10.2, 10.5, 10.6, deploy/machine/README.md, docs/api.md, changes/TASK-210.40.md.
- Tests: test_egress_hosts, test_egress_refused_networks, test_machine_egress, a real Incus test (test_a_refused_network_of_the_setting), frontend Settings and help tests.

Fix round (review verdict: merge, 8 findings):
- Merged main.
- Added tests P1 to P5: a list change that removes the literal of a refused address, and of a host address; a change between two non-empty lists; the scoped network 2001:db8::%1/48; the record address after a change during a connect. Mutants M5, M18, M11, M14 and M20 now fail.
- UI labels: address is "Refused: the address is not permitted"; closed is "Closed by a change of the list or the refused networks, or a stop".
- The read of the setting logs one warning for each change of the stored value when it drops a bad network or the value is not a list.
- Design 10.2 and deploy/machine/README.md: one sentence on DNS64 with an own NAT64 prefix.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
New operator-only harness setting machine.egress_refused_networks (IPv4 and IPv6 CIDR, at most 1000, canonical form, no restart). The egress proxy refuses each address in it after the DNS answer, also for a listed name; a change closes open tunnels to a refused address and re-checks flows during their connect (refuse_again). An IP literal on an agent's list still opens its one address, except on the protected ports of hagent. IPv4-mapped, translated, NAT64, 6to4 and Teredo forms stay refused. Settings › Machine agents › Network has one field. Design 10.2 and deploy/machine/README.md list the networks to add (router public address, home IPv6 prefixes, an own NAT64 prefix, with the DNS64 note) and how to find them. Security review: merge; the fix round added 5 tests (each review mutant now fails), clearer labels, a warning for a bad stored value. Incus on the VM: 56 passed, 1 skipped (x32), including a refused-network test with an open tunnel. Full check passed at b8a50600 (7809 app; frontend 1066). Released to the VM: a bad network gives settings_invalid, a save stores 203.0.113.7/32 and 2001:db8:1200::/56, reset to []. Lead fix after release: the host-bits error names the corrected network.
<!-- SECTION:FINAL_SUMMARY:END -->
