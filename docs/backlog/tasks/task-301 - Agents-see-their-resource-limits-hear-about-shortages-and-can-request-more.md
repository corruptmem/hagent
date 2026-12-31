---
id: TASK-301
title: 'Agents see their resource limits, hear about shortages, and can request more'
status: Done
assignee: []
created_date: '2026-12-31 14:56'
updated_date: '2026-12-31 18:15'
labels: []
dependencies: []
priority: high
ordinal: 560000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent does not know its real limits. When the kernel ends a process of it because of memory, nothing tells the agent, and df shows the disk of the whole host. The agent can read its limits and its use with hagent-cli, gets warnings and memory kills in its default inbox, and can request more memory, disk, CPU or processes. A person decides each request. The user asked for it on 2026-12-31.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 hagent-cli shows for memory, disk, CPU and processes: the limit, the use now, the peak where it is known, the most that a request can get now, and the memory kills since the start of the machine. The values are those of this machine and not of the host
- [x] #2 When the kernel ends a process of the machine because of memory, the default inbox gets one message with the time, the count, the use and, where it is known, the name of the process or the service. Many kills in a short time give one message
- [x] #3 The default inbox gets a warning before the memory, the disk or the processes are used up. It comes once for each crossing, not again and again near the limit
- [x] #4 The kill that ends the program of the agent itself is not lost: the message waits for the new start. A restart of the app or the machine gives no old message twice and loses none
- [x] #5 An agent can request more memory, disk, CPU or processes with a reason. A person approves, approves a smaller amount or denies. The limit changes with no restart where Incus allows it, and undo works
- [x] #6 The card shows the limit now, the wanted one, the real use and kills, and how much the host has free. It warns when the sum of the limits is more than the host has
- [x] #7 An agent cannot change a limit itself, and a request above the machine setting says so to the agent and the person (tests)
- [x] #8 The operator also sees memory kills on the page of the agent
- [x] #9 The default agent knows from its instructions or a skill what to do with these messages. A warning alone costs no endless model turns
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Plan approved on 2026-12-31. The numbers come from the metrics and the config of Incus and from the qgroup, never from the machine for a decision. Kills: one transaction for record and inbox item; a kill just before a crash can be missing and then comes as not confirmed. Warnings at 90 percent, armed again below 80. Request kind limits, one or more totals; an approval goes at most to the machine setting. An approval writes only the approved fields to Incus, and other limits set by hand stay. Undo never goes below the use. TASK-300 lands first, because both rebuild the table of the requests.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
hagent-cli self get-limits shows the limits, the use and the memory kills of the machine. The default inbox gets one message for memory kills and a warning at 90 percent of the memory, the disk or the processes. An agent requests more with the request kind limits; a person approves all, a smaller amount or nothing, and can undo. An approval sets Incus first and then saves. Limits that a person set only in Incus stay. Real runs in Incus: a memory kill, a full disk, approve and undo. Two reviews by another company's model, 9 MUST, all fixed. Landed as 691e3286. Not live. Known: a kill in the last 40 s before a crash can come as not confirmed.
<!-- SECTION:FINAL_SUMMARY:END -->
