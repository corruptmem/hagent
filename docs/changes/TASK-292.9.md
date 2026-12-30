- The mirror of a machine repository accepts a repository with more than one
  Git pack, for example after `git gc`. The app checks each pack alone, and
  it checks the links between the packs when it fetches `main` (TASK-292.9).
