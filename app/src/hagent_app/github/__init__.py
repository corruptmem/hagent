"""The GitHub App of the installation (TASK-66.11.1, design-code-first 21).

The app pushes the repository of each code agent with a remote to GitHub
with a private GitHub App. ``component.py`` holds the parts together.
"""

from hagent_app.github.component import GitHubComponent

__all__ = ["GitHubComponent"]
