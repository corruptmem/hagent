- If Incus fails at startup, the New machine agent page reports that the
  machine harness is unavailable.
- The app closes the Incus connection if startup fails or shutdown times
  out. A late state check can no longer reopen the connection.
