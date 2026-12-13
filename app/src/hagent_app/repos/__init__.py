"""The agent repositories of code agents (design-code-first sections 5 and 7).

The package imports nothing at load: the push machinery (``push.py``,
``remote.py``, ``git.py``) also serves the mirrors of machine repositories
(TASK-241.7), and a machine module must not load the code harness through
``component.py`` (``tests/test_harness_reach.py``). Import the modules
directly, for example ``hagent_app.repos.component.ReposComponent``.
"""
