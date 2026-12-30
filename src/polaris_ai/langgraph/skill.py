# Tencent is pleased to support the open source community by making polaris-python-ai available.
#
# Copyright (C) 2026 Tencent. All rights reserved.
#
# Licensed under the BSD 3-Clause License (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# https://opensource.org/licenses/BSD-3-Clause
#
# Unless required by applicable law or agreed to in writing, software distributed
# under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR
# CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Polaris Skill snapshots and native LangGraph tools."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

try:
    from langchain_core.tools import InjectedToolArg, tool
    from langgraph.prebuilt import ToolRuntime
    from pydantic import BaseModel, Field, InstanceOf, PlainSerializer
    from pydantic.json_schema import SkipJsonSchema

    from polaris_ai._skill import PolarisSkill, SkillRepository
except ImportError as error:
    raise ImportError(
        "Install polaris-python-ai[langgraph,langgraph-skill] to use Polaris Skills."
    ) from error

from polaris_ai._async import await_completion

from .context import PolarisLangGraphContext

_MAX_RESOURCE_BYTES = 256 * 1024


@dataclass(frozen=True)
class PolarisSkillSnapshot:
    """The Skills available to one graph execution."""

    skills: tuple[PolarisSkill, ...] = ()

    @property
    def skill_snapshot(self) -> PolarisSkillSnapshot:
        return self

    def get(self, name: str) -> PolarisSkill:
        for skill in self.skills:
            if skill.resource_name == name:
                return skill
        raise LookupError(f"Skill {name!r} is unavailable in this invocation")

    def prompt(self) -> str:
        if not self.skills:
            return ""
        descriptions = [
            {"name": skill.resource_name, "description": skill.description}
            for skill in self.skills
        ]
        return (
            "Available Skills. Use read_skill with an exact name for its instructions, "
            "and read_skill_resource for referenced text files.\n"
            + json.dumps(descriptions, ensure_ascii=False)
        )


class PolarisLangGraphSkillLoader(SkillRepository[PolarisSkill]):
    """Load Polaris Skills using a borrowed LangGraph context."""

    def __init__(self, polaris: PolarisLangGraphContext, **options):
        polaris._check_open()
        super().__init__(polaris.context, polaris.namespace, **options)
        self._polaris = polaris
        self._closing = False
        self._snapshot_lock = asyncio.Lock()
        self._readers = 0
        self._readers_done = asyncio.Event()
        self._readers_done.set()
        self._latest = PolarisSkillSnapshot()

    def _check_open(self):
        super()._check_open()
        self._polaris._check_open()
        if self._closing:
            raise RuntimeError("Polaris Skill loader is closing")

    def _create_skill(self, skill: PolarisSkill) -> PolarisSkill:
        return skill

    @property
    def tools(self):
        return read_skill, read_skill_resource

    @asynccontextmanager
    async def snapshot(self) -> AsyncIterator[PolarisSkillSnapshot]:
        """Refresh once and keep the installed assets available through this run."""
        self._check_open()
        self._readers += 1
        self._readers_done.clear()
        try:
            async with self._snapshot_lock:
                try:
                    self._latest = PolarisSkillSnapshot(tuple(await self.list_skills()))
                except Exception as error:
                    self._check_open()
                    self.logger.warning_throttled(
                        ("graph-snapshot", self.namespace, self.service_name),
                        "Could not refresh graph Skills: %s", error,
                    )
                    if self.service_name:
                        mounts = dict(self._refs)
                        self._latest = PolarisSkillSnapshot(tuple(
                            skill for skill in self._latest.skills
                            if skill.resource_name in mounts
                            and mounts[skill.resource_name] in ("", skill.version)
                        ))
                selected = self._latest
            yield selected
        finally:
            self._readers -= 1
            if not self._readers:
                self._readers_done.set()
                if self._closing:
                    await await_completion(asyncio.to_thread(super().close))

    def close(self):
        self._closing = True
        self._latest = PolarisSkillSnapshot()
        if not self._readers:
            super().close()

    async def async_close(self):
        self._closing = True
        await await_completion(self._close_snapshots())

    async def _close_snapshots(self):
        await self._readers_done.wait()
        self._latest = PolarisSkillSnapshot()
        await super().async_close()


def _read_resource(skill: PolarisSkill, relative_path: str) -> str:
    root = Path(skill.dir).resolve()
    relative = Path(relative_path)
    target = (root / relative).resolve()
    if relative.is_absolute() or not target.is_relative_to(root) or not target.is_file():
        raise ValueError("Choose a text file inside the Skill directory")
    with target.open("rb") as stream:
        data = stream.read(_MAX_RESOURCE_BYTES + 1)
    if len(data) > _MAX_RESOURCE_BYTES:
        raise ValueError("Skill resource exceeds the text size limit")
    return data.decode("utf-8-sig")


def _runtime_skill(runtime: ToolRuntime, name: str) -> PolarisSkill:
    snapshot = getattr(runtime.context, "skill_snapshot", None)
    if not isinstance(snapshot, PolarisSkillSnapshot):
        raise LookupError("This invocation has no Polaris Skill snapshot")
    return snapshot.get(name)


class _ReadSkillInput(BaseModel):
    name: str
    runtime: Annotated[
        SkipJsonSchema[
            Annotated[
                ToolRuntime, InstanceOf(),
                PlainSerializer(lambda _: None, return_type=type(None)),
            ]
        ],
        InjectedToolArg,
    ] = Field(repr=False)


class _ReadResourceInput(_ReadSkillInput):
    relative_path: str


@tool(args_schema=_ReadSkillInput)
async def read_skill(name: str, runtime: ToolRuntime) -> str:
    """Read the instructions for an available Polaris Skill."""
    return _runtime_skill(runtime, name).markdown


@tool(args_schema=_ReadResourceInput)
async def read_skill_resource(name: str, relative_path: str, runtime: ToolRuntime) -> str:
    """Read a text resource relative to an available Polaris Skill."""
    return await await_completion(
        asyncio.to_thread(_read_resource, _runtime_skill(runtime, name), relative_path),
    )
