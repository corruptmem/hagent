"""The helpers that the surface and the harnesses share (TASK-208.2).

The surface and each harness may import this package. It imports no
harness package. ``reviews`` holds the review convention of invocations,
``attachments`` the files of an invocation, ``threads`` the worker thread
call that a cancel cannot abandon, ``history`` the conversation
key and the update entry, and ``models`` the chat model factory.
"""
