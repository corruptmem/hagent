---
id: TASK-315
title: 'Chat: show the pictures of a message inline'
status: In Progress
assignee: []
created_date: '2027-01-01 01:45'
updated_date: '2027-01-01 01:46'
labels:
  - web
  - app
  - template
dependencies: []
priority: high
ordinal: 577000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent was asked to show a photo in the chat. The chat shows each file of a message only as a link to download. The agent looked at the photo with attach_file, which shows it to the model only, and then said that the photo is shown. Show pictures in the chat, and make the difference clear to the agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A PNG, JPEG, WebP or GIF file of a message, from the agent or from a person, shows as a picture in the chat on a phone and a desktop. A tap opens it large, and it can be downloaded
- [ ] #2 The app decides the type from the content, and a file that is no safe picture (SVG, HTML, a false name) stays a download and never runs code
- [ ] #3 The chat does not jump when a picture loads, and a missing or deleted file shows a clear text
- [ ] #4 The agent can put a picture into its answer, and its instructions say how. They say that attach_file shows a file to the model only
- [ ] #5 A run with gpt-6-luna: show me this picture, ends with the picture in the chat
<!-- AC:END -->
