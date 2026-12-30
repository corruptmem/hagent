"""A fake of an HA integration that keeps notes: the services that the app calls
(``hagent_app.tools.notes.EntityNotes``) and the event after a change."""

from __future__ import annotations

from typing import Any

from helpers.fake_ha import FakeCommandError, FakeHA

DOMAIN = "entity_notes"
EVENT = "entity_notes_storage_updated"
NAMES = (
    *("list_notes", "get_note", "set_note", "delete_note"),
    *("list_device_notes", "get_device_note", "set_device_note", "delete_device_note"),
)


class FakeNotes:
    """The notes of a ``FakeHA``. The registry of the app must load after it."""

    def __init__(self, ha: FakeHA, limit: int = 200) -> None:
        self.ha = ha
        self.limit = limit
        self.entities: dict[str, str] = {}
        self.devices: dict[str, str] = {}
        # The services that ran, in order.
        self.ran: list[str] = []
        self.broken = False
        ha.services[DOMAIN] = {name: {"fields": {}} for name in NAMES}
        ha.handlers["call_service"] = self._call

    async def _call(self, ha: FakeHA, msg: dict[str, Any]) -> Any:
        if msg["domain"] != DOMAIN:
            return await ha._call_service(msg)
        service, data = msg["service"], msg.get("service_data") or {}
        self.ran.append(service)
        if self.broken:
            raise FakeCommandError("home_assistant_error", "the notes are reloading")
        device = "device" in service
        notes = self.devices if device else self.entities
        target = data.get("device_id" if device else "entity_id", "")
        result: dict[str, Any] = {"context": {"id": "ctx-note"}}
        if service.startswith("list"):
            # The two forms that the integration can give.
            result["response"] = {
                "notes": {
                    k: v if device else {"text": v, "updated_at": 1}
                    for k, v in notes.items()
                }
            }
        elif service.startswith("get"):
            result["response"] = {"note": notes.get(target, "")}
        else:
            text = data.get("note", "").strip()
            if len(text) > self.limit:
                msg_text = f"Note exceeds the maximum length of {self.limit} characters"
                raise FakeCommandError("service_validation_error", msg_text)
            await self.write(target, text)
        return result

    async def write(self, target: str, text: str) -> None:
        """A change of a note, as a person does it in HA."""
        notes = self.entities if "." in target else self.devices
        if text:
            notes[target] = text
        else:
            notes.pop(target, None)
        await self.ha.fire_event(EVENT, {})
