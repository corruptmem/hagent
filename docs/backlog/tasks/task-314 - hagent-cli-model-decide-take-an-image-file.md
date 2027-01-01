---
id: TASK-314
title: 'hagent-cli model decide: take an image file'
status: Done
assignee: []
created_date: '2027-01-01 01:39'
updated_date: '2027-01-01 01:53'
labels:
  - cli
dependencies: []
priority: medium
ordinal: 576000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent had to ask a decision model about a photo. The command has no option for an image. The help names --body with no example, INPUT silently replaced the input of --body, so the model never saw the photo, and INPUT and --body both read stdin. The agent needed seven tries and then called the route itself.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 hagent-cli model decide --image FILE asks about a picture, with or without a text, and the option repeats
- [x] #2 The command finds the type of the file, refuses a file that is no supported picture or too large with a clear message, and prints no binary data
- [x] #3 INPUT or --image together with an input in --body is a clear error, not a silent replacement. Two arguments that both read stdin are a clear error for each command
- [x] #4 The help has an example with a picture, and the instructions of the agent name it in a few words
- [x] #5 A call with the decision model of the playground proves the form once with a real picture
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
hagent-cli model decide takes --image FILE, more than once, with or without a text. It finds the type from the content and refuses other files and more than 24 MiB. An input in --body together with INPUT or --image, and two arguments that read stdin, are clear errors. One real call with gpt-6-luna and a made picture gave the right answer. Landed as d8faac54. Not live.
<!-- SECTION:FINAL_SUMMARY:END -->
