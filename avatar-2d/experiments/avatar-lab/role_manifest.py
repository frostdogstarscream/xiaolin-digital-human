"""The rehearsal accepts fictional local resources only. No remote URLs or executable names."""
from dataclasses import dataclass, fields
import json
import re

from lab_services import key

ROLE = re.compile(r"studio-[a-z][a-z0-9-]{1,23}")
MODELS = ("flash-replay", "seed-replay")
VOICES = ("bright", "soft", "clear")
LOOKS = ("amber", "cyan", "iris")
TOOLS = ("guide", "schedule", "consult")
BLOCKED = ("xiaolin", "peizong", "小霖", "范晓晴")


def validate_role(value):
    if (not isinstance(value, str) or not ROLE.fullmatch(value)
            or any(x in value for x in BLOCKED)):
        raise ValueError("Fictional role required")
    return value


def label(value, limit):
    if (not isinstance(value, str) or not value.strip() or value.strip() != value
            or len(value) > limit or not value.isprintable() or '://' in value
            or any(x in key(value) for x in BLOCKED)):
        raise ValueError("Invalid rehearsal text")
    return value


@dataclass(frozen=True, slots=True)
class Manifest:
    role: str
    name: str
    intro: str
    wake: str
    model: str
    voice: str
    look: str
    speed: int
    mouth: int
    memory: bool
    fay_persona: bool
    fay_dialogue: bool
    fay_tools: bool
    tools: tuple[tuple[str, str], ...]
    articles: tuple[tuple[str, str], ...]

    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict) or set(data) != {f.name for f in fields(cls)}:
            raise ValueError("Manifest fields mismatch")
        validate_role(data["role"])
        for k, limit in (("name", 16), ("intro", 160), ("wake", 12)):
            label(data[k], limit)
        for k, choices in (("model", MODELS), ("voice", VOICES), ("look", LOOKS)):
            if data[k] not in choices:
                raise ValueError("Unsupported local component")
        for k, low, high in (("speed", 80, 120), ("mouth", 60, 140)):
            if type(data[k]) is not int or not low <= data[k] <= high:
                raise ValueError("Invalid adjustment")
        for k in ("memory", "fay_persona", "fay_dialogue", "fay_tools"):
            if type(data[k]) is not bool:
                raise ValueError("Invalid switch")
        tools, articles = data["tools"], data["articles"]
        if not isinstance(tools, dict) or not set(tools) <= set(TOOLS):
            raise ValueError("Unknown tool")
        if not isinstance(articles, list) or len(articles) > 24:
            raise ValueError("Invalid catalogue")
        pairs = []
        for row in articles:
            if not isinstance(row, list) or len(row) != 2:
                raise ValueError("Invalid QA")
            pairs.append((label(row[0], 80), label(row[1], 480)))
        if len({key(q) for q, _ in pairs if key(q)}) != len(pairs):
            raise ValueError("Duplicate QA")
        return cls(**dict(data, tools=tuple((k, label(v, 240)) for k, v in sorted(tools.items())),
                          articles=tuple(pairs)))

    def public(self):
        return dict({f.name: getattr(self, f.name) for f in fields(self)},
                    tools=dict(self.tools), articles=[list(x) for x in self.articles])

    def canonical(self):
        return json.dumps(self.public(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
