- The playground can run as a permanent service of one computer, open for its private
  network with Tailscale: `mise run playground:service install`. One command updates it
  to `main`, to a branch or to a commit. When the build or the start fails, the old
  version runs. The new setting `HAGENT_PLAYGROUND_HOST` names a computer with a TLS proxy
  in front of a playground (TASK-281.5).
