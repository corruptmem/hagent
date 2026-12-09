- `git.restore` of a code agent keeps the executable bit: a file of mode
  100755 in the commit gets the mode 0700 in the tree, so a later
  `git.commit` keeps the mode 100755. Before, each restored file got the
  mode 0600, and the next commit stored 100644.
- The commits of the app and of the operator keep the mode of each file of
  `main`. Before, each file of these commits got the mode 100644.
