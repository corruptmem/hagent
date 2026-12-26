"""Rooms: conversations of agents and people (TASK-268.2, design section 7.8).

``store.py`` holds the rules and the tables. ``service.py`` posts a message and
hands its mentions to the router. ``api.py`` serves the people, and
``machine/room_routes.py`` serves the agents. ``hearing.py`` decides which messages
an agent hears, ``news.py`` puts them into its inbox, and ``reactions.py`` holds the
emojis on the messages.
"""
