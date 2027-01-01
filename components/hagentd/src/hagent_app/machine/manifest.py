"""The manifest of a machine image (TASK-297.1, design-machine section 3.5.1).

A **manifest** is a small JSON file. It tells hagent which skills and settings
the agent program of an image has. The image has it at ``/etc/hagent-manifest.json``,
and the release has the same bytes at the address of the image with
``.manifest.json`` at its end. So the New machine agent page can show the skills
and the settings with no download of the image.

The file is untrusted. ``parse`` checks its size, its form, each type and each
count. A text is one line of plain text: hagent never reads it as HTML or as
Markdown. An unknown field has no effect. An unknown type of a setting is an
error: the page has no control for it.

The operator chooses in the definition field ``machine.template``. A **choice**
is one entry of this field. ``errors`` checks the choices of a new agent.
``accepted`` gives the choices that the machine gets.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self, get_args

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from hagent_app.agents.definition import ReasoningEffort
from hagent_app.skills.format import MAX_NAME, SkillFormatError, check_name

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hagent_app.agents.definition import MachineTemplate, TemplateValue

MANIFEST_VERSION = 1
# The end of the address of the manifest of a release.
SUFFIX = ".manifest.json"
MAX_BYTES = 64 * 1024
MAX_SKILLS = 50
MAX_SETTINGS = 50
MAX_CHOICES = 50
MAX_LABEL = 100
MAX_TEXT = 1024
MAX_VALUE = 1000
MAX_NUMBER = 1e15
# The errors that one message names.
_SHOWN_ERRORS = 3
_SHOWN_CHARS = 300
# Control characters, characters with no visible form or that turn the text, half
# of a surrogate pair, and the line and paragraph separators.
_NOT_PLAIN = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_MODEL_KEY = r"^(openai|openrouter|anthropic)/[^\s*?\[\]]{1,200}$"


class ManifestError(ValueError):
    """The bytes are no manifest that hagent takes."""


def _plain(text: str) -> str:
    if any(unicodedata.category(c) in _NOT_PLAIN for c in text):
        msg = "the text must be one line with no hidden characters"
        raise ValueError(msg)
    return text


def _filled(text: str) -> str:
    if not text.strip():
        msg = "the text is blank"
        raise ValueError(msg)
    return text


def _skill_name(name: str) -> str:
    try:
        return check_name(name)
    except SkillFormatError as err:
        raise ValueError(str(err)) from None


_Plain = AfterValidator(_plain)
_Label = Annotated[str, Field(max_length=MAX_LABEL), _Plain, AfterValidator(_filled)]
_Text = Annotated[str, Field(max_length=MAX_TEXT), _Plain]
_Value = Annotated[str, Field(max_length=MAX_VALUE), _Plain]
_Number = Annotated[
    int | float, Field(ge=-MAX_NUMBER, le=MAX_NUMBER, allow_inf_nan=False)
]
_ModelKey = Annotated[str, Field(pattern=_MODEL_KEY), _Plain]


class _Part(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)


class Skill(_Part):
    """One skill of the template. ``default``: on for a new agent."""

    name: Annotated[str, Field(max_length=MAX_NAME), AfterValidator(_skill_name)]
    title: Annotated[str, Field(max_length=MAX_LABEL), _Plain] = ""
    description: _Text = ""
    default: bool


class _Setting(_Part):
    key: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")]
    label: _Label
    help: _Text = ""

    def problem(self, value: TemplateValue) -> str | None:
        """Why the setting does not take ``value``, or ``None``."""
        raise NotImplementedError


class Option(_Part):
    """One value of a setting of the type ``choice``."""

    value: _Value
    label: _Label
    hint: _Text = ""


class ChoiceSetting(_Setting):
    type: Literal["choice"]
    default: _Value
    choices: Annotated[tuple[Option, ...], Field(min_length=1, max_length=MAX_CHOICES)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        values = [c.value for c in self.choices]
        if len(set(values)) != len(values):
            msg = "two choices have the same value"
            raise ValueError(msg)
        if self.default not in values:
            msg = "the default is none of the choices"
            raise ValueError(msg)
        return self

    def problem(self, value: TemplateValue) -> str | None:
        good = isinstance(value, str) and value in {c.value for c in self.choices}
        return None if good else "the value is none of the choices"


class ToggleSetting(_Setting):
    type: Literal["toggle"]
    default: bool

    def problem(self, value: TemplateValue) -> str | None:
        return None if isinstance(value, bool) else "the value must be true or false"


class TextSetting(_Setting):
    type: Literal["text"]
    default: _Value | None = None

    def problem(self, value: TemplateValue) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or len(value) > MAX_VALUE:
            return f"the value must be a text of at most {MAX_VALUE} characters"
        try:
            _plain(value)
        except ValueError as err:
            return str(err)
        return None


class NumberSetting(_Setting):
    type: Literal["number"]
    default: _Number | None = None
    min: _Number | None = None
    max: _Number | None = None
    # Only whole numbers. A manifest from before this field takes each number.
    integer: bool = False

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.min is not None and self.max is not None and self.min > self.max:
            msg = "min is more than max"
            raise ValueError(msg)
        if self.default is not None and (problem := self.problem(self.default)):
            msg = f"the default is not valid: {problem}"
            raise ValueError(msg)
        return self

    def problem(self, value: TemplateValue) -> str | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int | float):
            return "the value must be a number"
        if self.integer and not float(value).is_integer():
            return "the value must be a whole number"
        if self.min is not None and value < self.min:
            return f"the value must be at least {self.min:g}"
        if self.max is not None and value > self.max:
            return f"the value must be at most {self.max:g}"
        return None


class ModelSetting(_Setting):
    """A key of the allowed models, for example ``openai/gpt-5.2``. The channel
    checks the model at each call: the list of the allowed models can change."""

    type: Literal["model"]
    default: _ModelKey | None = None

    def problem(self, value: TemplateValue) -> str | None:
        if value is None:
            return None
        if isinstance(value, str) and re.fullmatch(_MODEL_KEY, value):
            return None
        return "the value must be a model key, for example openai/gpt-5.2"


class EffortSetting(_Setting):
    type: Literal["effort"]
    default: ReasoningEffort | None = None

    def problem(self, value: TemplateValue) -> str | None:
        efforts = get_args(ReasoningEffort)
        if value is None or value in efforts:
            return None
        return f"the value must be one of {', '.join(efforts)}"


type Setting = Annotated[
    ChoiceSetting
    | ToggleSetting
    | TextSetting
    | NumberSetting
    | ModelSetting
    | EffortSetting,
    Field(discriminator="type"),
]


def _unique(what: str, names: Sequence[str]) -> None:
    if len(set(names)) != len(names):
        msg = f"two {what} have the same name"
        raise ValueError(msg)


_Unit = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_@.-]+\.service$", max_length=255)]


class Manifest(_Part):
    """The manifest of one image, after the check."""

    # Not a ``Literal``: ``true`` is equal to 1.
    manifest: Annotated[int, Field(ge=MANIFEST_VERSION, le=MANIFEST_VERSION)]
    name: _Label
    agent_service: _Unit | None = None
    agent_worker: Annotated[tuple[_Label, ...], Field(max_length=16)] = ()
    image_services: (
        Annotated[
            tuple[Annotated[str, Field(max_length=255), _Plain], ...],
            Field(max_length=1024),
        ]
        | None
    ) = None
    description: _Text = ""
    skills: Annotated[tuple[Skill, ...], Field(max_length=MAX_SKILLS)] = ()
    settings: Annotated[tuple[Setting, ...], Field(max_length=MAX_SETTINGS)] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        _unique("skills", [s.name for s in self.skills])
        _unique("settings", [s.key for s in self.settings])
        return self

    def to_data(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    def problems(self, template: MachineTemplate) -> dict[tuple[str, str], str]:
        """Why this image does not take a choice, by the part and the name."""
        skills = {s.name for s in self.skills}
        settings = {s.key: s for s in self.settings}
        found = {
            ("skills", name): "the image has no such skill"
            for name in template.skills
            if name not in skills
        }
        for key, value in template.settings.items():
            setting = settings.get(key)
            problem = (
                "the image has no such setting"
                if setting is None
                else setting.problem(value)
            )
            if problem is not None:
                found["settings", key] = problem
        return found


# An image with no manifest takes no choice.
NONE = Manifest(manifest=MANIFEST_VERSION, name="none")


def errors(
    manifest: Manifest | None, template: MachineTemplate
) -> list[dict[str, Any]]:
    """The errors of the choices, in the form of a definition check."""
    return [
        {
            "loc": ["machine", "template", part, name],
            "msg": problem,
            "type": "template_choice",
        }
        for (part, name), problem in (manifest or NONE).problems(template).items()
    ]


def accepted(
    manifest: Manifest | None, template: MachineTemplate
) -> tuple[dict[str, bool], dict[str, TemplateValue]]:
    """The choices that the image takes: the skills and the settings. A definition
    can hold another one, for example after a copy to the default image."""
    bad = (manifest or NONE).problems(template)
    return (
        {k: v for k, v in template.skills.items() if ("skills", k) not in bad},
        {k: v for k, v in template.settings.items() if ("settings", k) not in bad},
    )


@functools.lru_cache(maxsize=32)
def parse(data: bytes) -> Manifest:
    """The manifest in ``data``. Raise ``ManifestError`` with the reason."""
    if len(data) > MAX_BYTES:
        msg = f"it is larger than {MAX_BYTES} bytes"
        raise ManifestError(msg)
    try:
        return Manifest.model_validate_json(data)
    except ValidationError as err:
        raise ManifestError(_reason(err)) from None


def _reason(err: ValidationError) -> str:
    found = err.errors(include_url=False, include_context=False, include_input=False)
    if any(e["loc"] == ("manifest",) for e in found):
        return f"this hagent needs a manifest of the version {MANIFEST_VERSION}"
    parts = []
    for one in found[:_SHOWN_ERRORS]:
        where = ".".join(str(p) for p in one["loc"])
        parts.append(f"{where}: {one['msg']}" if where else one["msg"])
    more = len(found) - _SHOWN_ERRORS
    if more > 0:
        parts.append(f"and {more} more")
    return "; ".join(p[:_SHOWN_CHARS] for p in parts)
