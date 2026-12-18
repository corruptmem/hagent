"""The argument models of the tools of the client library.

The app generates this file from its tool registry. Do not edit it.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class HaAdminChange(_Args):
    """The arguments of ``ha.admin_change``."""

    command: dict[str, Any]


class HaAdminRead(_Args):
    """The arguments of ``ha.admin_read``."""

    command: dict[str, Any]


class HaCallService(_Args):
    """The arguments of ``ha.call_service``."""

    domain: str
    service: str
    target: dict[str, Any] | None = None
    data: dict[str, Any] | None = None
    return_response: bool | None = None


class HaFindEntities(_Args):
    """The arguments of ``ha.find_entities``."""

    query: str | None = None
    domain: str | None = None
    area_id: str | None = None
    limit: int | None = None


class HaGetHistory(_Args):
    """The arguments of ``ha.get_history``."""

    entity_ids: list[Any]
    start: str
    end: str | None = None
    output_file: str | None = None


class HaGetState(_Args):
    """The arguments of ``ha.get_state``."""

    entity_id: str | list[Any]
    attributes: bool | list[Any] | None = None
    times: bool | None = None


class HaGetStatistics(_Args):
    """The arguments of ``ha.get_statistics``."""

    statistic_ids: list[Any]
    start: str
    end: str | None = None
    period: str | None = None
    output_file: str | None = None


class KnowledgeDelete(_Args):
    """The arguments of ``knowledge.delete``."""

    store_id: str
    path: str
    base_version: int | None = None


class KnowledgeList(_Args):
    """The arguments of ``knowledge.list``."""

    store_id: str | None = None
    output_file: str | None = None


class KnowledgeRead(_Args):
    """The arguments of ``knowledge.read``."""

    store_id: str
    path: str
    section: str | None = None
    output_file: str | None = None


class KnowledgeSearch(_Args):
    """The arguments of ``knowledge.search``."""

    query: str
    store_ids: list[Any] | None = None
    limit: int | None = None


class KnowledgeWrite(_Args):
    """The arguments of ``knowledge.write``."""

    store_id: str
    path: str
    mode: str
    content: str
    old_text: str | None = None
    base_version: int | None = None


class LlmAsk(_Args):
    """The arguments of ``llm.ask``."""

    model: dict[str, Any]
    question: str
    instructions: str | None = None
    max_output_tokens: int | None = None


class LlmDecide(_Args):
    """The arguments of ``llm.decide``."""

    model: dict[str, Any] | None = None
    values: dict[str, Any]
    questions: list[Any]


class LlmListModels(_Args):
    """The arguments of ``llm.list_models``."""

    provider: str | None = None
    text: str | None = None
    reasoning: bool | None = None
    limit: int | None = None
    usage: str | None = None
    purpose: str | None = None
    sort: str | None = None


class OperatorAsk(_Args):
    """The arguments of ``operator.ask``."""

    question: str
    options: list[Any] | None = None
    multi_select: bool | None = None
    allow_text: bool | None = None


class OperatorRequestCall(_Args):
    """The arguments of ``operator.request_call``."""

    tool: str
    arguments: dict[str, Any] | None = None


class OutputSet(_Args):
    """The arguments of ``output.set``."""

    values: dict[str, Any]
    attributes: dict[str, Any] | None = None


class PeerList(_Args):
    """The arguments of ``peer.list``."""


class PeerSend(_Args):
    """The arguments of ``peer.send``."""

    to: str
    text: str


class RadioGetDevice(_Args):
    """The arguments of ``radio.get_device``."""

    address: str


class RadioGetHistory(_Args):
    """The arguments of ``radio.get_history``."""

    since: str
    until: str | None = None
    device: str | None = None
    scanner: str | None = None
    resolution: str | None = None
    bucket_minutes: int | None = None
    limit: int | None = None


class RadioListDevices(_Args):
    """The arguments of ``radio.list_devices``."""

    since: str | None = None
    identity: str | None = None
    resolved: bool | None = None
    manufacturer: int | None = None
    scanner: str | None = None
    area: str | None = None
    limit: int | None = None


class RadioListPresent(_Args):
    """The arguments of ``radio.list_present``."""


class RadioListScanners(_Args):
    """The arguments of ``radio.list_scanners``."""


class SelfListPins(_Args):
    """The arguments of ``self.list_pins``."""


class SelfPin(_Args):
    """The arguments of ``self.pin``."""

    title: str
    text: str | None = None
    message_id: str | None = None


class SelfUnpin(_Args):
    """The arguments of ``self.unpin``."""

    pin_id: str
