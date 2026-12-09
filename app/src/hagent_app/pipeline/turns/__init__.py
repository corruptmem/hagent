"""Agent turns and the agent history in epochs (task-10, task-24).

See ``app/README.md`` (section "How to run an agent turn") and design
sections 9.5, 11, 13.1 and 13.2.
"""

from hagent_app.common.attachments import Attachment
from hagent_app.pipeline.turns.component import TurnsComponent, TurnsUnavailableError
from hagent_app.pipeline.turns.config import TurnsConfig
from hagent_app.pipeline.turns.epochs import EpochChange, EpochManager
from hagent_app.pipeline.turns.history import HistoryIndex, TurnHistory
from hagent_app.pipeline.turns.models import (
    CompactionRecord,
    EpochRecord,
    HistoryEntry,
    StopReason,
    ToolCallRecord,
    TurnInput,
    TurnRecord,
    TurnResult,
    TurnStatus,
    TurnUsage,
)
from hagent_app.pipeline.turns.prompt import Prompt, PromptBuilder
from hagent_app.pipeline.turns.runner import TurnRunner, model_tool_name, turn_model_ref
from hagent_app.pipeline.turns.summaries import SUMMARY_INSTRUCTIONS, summary_model_ref

__all__ = [
    "SUMMARY_INSTRUCTIONS",
    "Attachment",
    "CompactionRecord",
    "EpochChange",
    "EpochManager",
    "EpochRecord",
    "HistoryEntry",
    "HistoryIndex",
    "Prompt",
    "PromptBuilder",
    "StopReason",
    "ToolCallRecord",
    "TurnHistory",
    "TurnInput",
    "TurnRecord",
    "TurnResult",
    "TurnRunner",
    "TurnStatus",
    "TurnUsage",
    "TurnsComponent",
    "TurnsConfig",
    "TurnsUnavailableError",
    "model_tool_name",
    "summary_model_ref",
    "turn_model_ref",
]
