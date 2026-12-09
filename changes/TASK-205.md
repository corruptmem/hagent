- `git.commit` of a code agent keeps the executable bit: a file that its
  owner can run in the tree gets the mode 100755, as with `git add`. A
  change of the bit only is now a change, and `git.diff` shows it.
  Before, each committed file got the mode 100644.
- `git.commit` refuses a symlink of `main` with a new target
  (`refused_files`). Before, the commit left the change out with no error.
