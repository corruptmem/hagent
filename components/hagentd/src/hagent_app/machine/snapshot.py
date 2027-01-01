"""Validate the single bounded response from the untrusted guest."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

from hagent_app.machine.process_groups import Process, clean, title_of

MAX_OUTPUT = 8 * 1024 * 1024
_MAX = 2**53 - 1
_Number = Annotated[int, Field(ge=0, le=_MAX)]
_Port = Annotated[int, Field(ge=1, le=65535)]
_Ports = Annotated[list[_Port], Field(max_length=2048)]
_Unit = Annotated[str, Field(max_length=255)]


class Sample(BaseModel):
    pid: int = Field(ge=1, le=9999999)
    parent: int = Field(ge=0, le=9999999)
    started: _Number
    ticks: _Number
    pages: _Number
    name: str = Field(max_length=256)
    unit: _Unit
    cmd: str = Field(max_length=1200)
    ports: _Ports = []

    def process(self, chars: int) -> Process:
        args = tuple(self.cmd.rstrip("\0").split("\0"))
        command = clean(" ".join(args) or f"[{self.name}]", chars)
        unit = (
            self.unit
            if self.unit.endswith(".service")
            and "/" not in self.unit
            and self.unit.isprintable()
            else ""
        )
        return Process(
            self.pid,
            self.started,
            self.ticks,
            min(self.pages * 4096, _MAX),
            command,
            self.parent,
            unit,
            args,
            title_of(args, command),
        )


class Snapshot(BaseModel):
    rows: list[Sample] = Field(min_length=1, max_length=5000)
    more: bool
    uptime: _Number
    listening: _Ports | None = None
    descriptions: dict[_Unit, Annotated[str, Field(max_length=101)]] = Field(
        default_factory=dict, max_length=5000
    )
