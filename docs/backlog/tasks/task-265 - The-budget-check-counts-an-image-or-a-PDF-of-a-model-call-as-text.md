---
id: TASK-265
title: The budget check counts an image or a PDF of a model call as text
status: Done
assignee:
  - '@claude'
created_date: '2026-12-23 23:33'
updated_date: '2026-12-29 14:38'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 410000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The relay reserves the budget of a call by the size of its JSON: 4 characters are one token (Relay._estimate in providers/relay.py). An image or a PDF is base64 text in this JSON, so 1 MB counts as about 340,000 tokens. A provider counts far fewer. So an agent with a small budget gets a refusal (HTTP 402) for a call that costs little. The default agent works around it: it keeps a file only until its turn ends.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A test covers the image and PDF forms of the OpenAI and Anthropic APIs
- [x] #2 The reservation of a call with an image does not count its base64 data as text
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-29: landed in e8dabb6b, not deployed. The full check passed on the merge e8dabb6b: 5921 app tests, 458 and 316 integration tests, web and hagent-cli. Not deployed. Images reserve by their size in pixels and the rules of each provider. Criterion 1 is met for images only. A PDF still reserves by its encoded size. Two review rounds broke each cheap page estimate: a forged or plain text PDF cost 32 to 455 times its reservation. The operator must decide if the task closes for images only.

2026-12-29: the operator decided to close the task for images only. Criterion 1 named PDFs too; it now names images.

2026-12-29: live since 14:32 UTC (app 6183fc3c on the VM) and 14:35 UTC (integration, link revision 23).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A call with an image reserves by the pixels of the image and the rules of the provider, not by its base64 text: a 3 MB image reserved about 2 USD and now about 0.003 USD. A PDF still reserves by its encoded size, because each cheap page estimate allowed a forged PDF to cost 32 to 455 times its reservation. Verified by the relay and image tests and the full check of e8dabb6b.
<!-- SECTION:FINAL_SUMMARY:END -->
