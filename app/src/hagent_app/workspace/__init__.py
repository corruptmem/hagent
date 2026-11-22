"""Per-agent analysis workspaces (design section 13.5)."""

from hagent_app.workspace.component import (
    DEFAULT_QUOTA_MB,
    WorkspacesComponent,
    WorkspacesHandle,
)
from hagent_app.workspace.files import (
    AgentWorkspace,
    FileInfo,
    WorkspaceError,
    Workspaces,
    check_path,
)

__all__ = [
    "DEFAULT_QUOTA_MB",
    "AgentWorkspace",
    "FileInfo",
    "WorkspaceError",
    "Workspaces",
    "WorkspacesComponent",
    "WorkspacesHandle",
    "check_path",
]
