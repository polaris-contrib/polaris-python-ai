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

"""AgentScope adapter for published and mounted Polaris Skills."""

try:
    from agentscope.skill import Skill, SkillLoaderBase

    from polaris_ai._skill import (
        PolarisSkill,
        PolarisSkillLoadError,
        PolarisSkillNotFoundError,
        PolarisSkillRepositoryInfo,
        SkillRepository,
    )
except ImportError as error:
    raise ImportError(
        "PolarisSkillLoader requires pip install 'polaris-python-ai[agentscope]'."
    ) from error

__all__ = [
    "PolarisSkillLoader",
    "PolarisSkillLoadError",
    "PolarisSkillNotFoundError",
    "PolarisSkillRepositoryInfo",
]


class PolarisSkillLoader(SkillRepository[Skill], SkillLoaderBase):
    """Load published or mounted Polaris Skills into an AgentScope Toolkit."""

    def _create_skill(self, skill: PolarisSkill) -> Skill:
        return Skill(
            name=skill.name,
            description=skill.description,
            dir=skill.dir,
            markdown=skill.markdown,
            updated_at=skill.updated_at,
        )
