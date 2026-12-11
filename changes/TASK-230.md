- Find and install skills (TASK-230). Settings › Code › Skills has a search
  box for the skill library and for public GitHub repositories. It also takes
  a GitHub URL. The app shows the source, the commit, the text and the files
  before Install, and it installs exactly this commit. An update is always a
  decision of the operator, with the same preview.
- A code agent can select an installed skill, and "On for new agents" works
  for it. Agents that exist keep their selection. A skill that the operator
  did not write reaches the model as tool output, not as instructions.
- The app refuses to delete a shared skill that an agent or a default uses,
  and names the users. A shared skill cannot take the name of a skill that
  the app ships.
