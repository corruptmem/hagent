"""The ``turns`` section of ``options.json``."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TurnsConfig:
    """Limits for prompts, history and compaction (design section 13.1).

    - ``tool_result_max_chars``: the hard limit. The model receives at
      most this many characters of one tool result. History keeps the full
      result. It also caps the summary threshold (``tool_results.py``).
    - ``tool_summary_input_chars``: the summary model of a large tool
      result reads at most this many characters of it (start and end).
    - ``tool_summary_max_chars``: the maximum length of that summary.
    - ``tool_result_quota_share``: the share of the workspace quota that
      the result files of large tool results can use (0 to 1). It applies
      only to agents with ``workspace.eviction`` ``off`` (task-50). With
      ``lru``, result files are part of the workspace eviction and this
      option has no effect. It stays a valid key, so that an existing
      ``options.json`` still loads.
    - ``history_max_chars``: the size limit of the history of an epoch:
      the sum of the text lengths of its entries. At the start of the next
      turn after the history reaches it, a new epoch starts.
    - ``record_max_chars``: the maximum length of one turn entry or update
      entry in the history.
    - ``message_max_chars``: the maximum length of the entry of a
      conversation turn (Assist or chat).
    - ``summary_max_chars``: the maximum length of an epoch summary.
    - ``carry_conversations`` and ``carry_messages``: a new epoch carries
      the latest ``carry_messages`` turns of each of the latest
      ``carry_conversations`` conversations of the old epoch in full.
    - ``compaction_target_tokens``: inside a turn, the compaction strategy
      clears old tool results when the context is larger than this.
    - ``compaction_min_clear_tokens``: the minimum saving of one clear. A
      clear changes the start of the conversation, so a small saving costs
      more in cache misses than it saves (design section 13.2).
    - ``compaction_keep_pairs``: the latest tool results that stay.
    - ``index_max_entries``: the maximum entries of one store index.
    - ``main_file_max_chars``: the size limit of an injected main file. The
      prompt holds at most this many characters of each main file.
    - ``main_file_warn_fraction``: at this part of the limit, the runtime
      asks the agent to shorten the main file.
    """

    tool_result_max_chars: int = 8_000
    tool_summary_input_chars: int = 60_000
    tool_summary_max_chars: int = 2_000
    tool_result_quota_share: float = 0.25
    history_max_chars: int = 120_000
    record_max_chars: int = 1_000
    message_max_chars: int = 4_000
    summary_max_chars: int = 4_000
    carry_conversations: int = 3
    carry_messages: int = 4
    compaction_target_tokens: int = 60_000
    compaction_min_clear_tokens: int = 4_000
    compaction_keep_pairs: int = 2
    index_max_entries: int = 50
    main_file_max_chars: int = 16_000
    main_file_warn_fraction: float = 0.8
