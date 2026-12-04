"""Prompt templates are versioned YAML assets in /prompts (never hard-coded in functions).

File name convention: <name>.v<version>.yaml, e.g. rag_answer.v3.yaml -> id "rag_answer.v3".
Placeholders use {{variable}} syntax.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

log = logging.getLogger("prompts")
_PLACEHOLDER = re.compile(r"{{\s*(\w+)\s*}}")


@dataclass(frozen=True)
class PromptTemplate:
    name: str
    version: str
    description: str
    response_format: str  # "json" | "text"
    system: str
    user: str
    few_shot: list = field(default_factory=list)
    file: str = ""

    @property
    def id(self) -> str:
        return f"{self.name}.v{self.version}"

    @property
    def json_mode(self) -> bool:
        return self.response_format == "json"

    def messages(self, **variables: str) -> list[dict]:
        msgs = [{"role": "system", "content": render(self.system, variables)}]
        for example in self.few_shot:
            msgs.append({"role": "user", "content": render(example["user"], variables)})
            msgs.append({"role": "assistant", "content": example["assistant"].strip()})
        msgs.append({"role": "user", "content": render(self.user, variables)})
        return msgs


def render(text: str, variables: dict) -> str:
    def repl(match: re.Match) -> str:
        key = match.group(1)
        if key not in variables:
            raise KeyError(f"missing prompt variable: {key}")
        return str(variables[key])
    return _PLACEHOLDER.sub(repl, text).strip()


class PromptRegistry:
    def __init__(self, directory: str):
        self.directory = Path(directory)
        self.templates: dict[str, PromptTemplate] = {}
        self.reload()

    def reload(self) -> None:
        templates = {}
        for path in sorted(self.directory.glob("*.yaml")):
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            tpl = PromptTemplate(name=data["name"], version=str(data["version"]),
                                 description=data.get("description", "").strip(),
                                 response_format=data.get("response_format", "text"),
                                 system=data["system"], user=data["user"], few_shot=data.get("few_shot") or [],
                                 file=path.name)
            expected = f"{tpl.id}.yaml"
            if path.name != expected:
                raise ValueError(f"prompt file {path.name} must be named {expected}")
            templates[tpl.id] = tpl
        self.templates = templates
        log.info("loaded %d prompt templates: %s", len(templates), ", ".join(sorted(templates)))

    def get(self, template_id: str) -> PromptTemplate:
        if template_id not in self.templates:
            raise KeyError(f"unknown prompt template '{template_id}'")
        return self.templates[template_id]

    def catalogue(self) -> list[dict]:
        return [{"id": t.id, "name": t.name, "version": t.version, "file": t.file, "description": t.description,
                 "response_format": t.response_format, "few_shot_examples": len(t.few_shot)}
                for t in self.templates.values()]
