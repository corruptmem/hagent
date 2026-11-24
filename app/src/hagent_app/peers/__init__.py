"""Messages between peer agents (task-55).

``peers/service.py`` holds the peer service. ``peers/rules.py`` holds the
link rule that the router also runs. This package imports nothing at load
time, so that the router can import ``peers.rules`` without a cycle.
"""
