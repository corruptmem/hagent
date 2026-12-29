- The UI shows which build of hagent runs: the version, the short commit and
  the build time. The line is at the end of Settings and in the popover of the
  health status. `GET api/session` gives the values in `build`. The image build
  (`deploy/standalone/build.sh`) puts the commit and the build time into the
  image. A source run shows "development build".
