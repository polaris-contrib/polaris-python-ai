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

"""Run an AgentScope A2A Agent whose mounted Skills refresh without a restart."""

import asyncio

from examples.agentscope.a2a.provider.main import main as provider_main

DEFAULT_SERVICE = "polaris-dynamic-skill-agent"
DEFAULT_REFRESH_INTERVAL = 0.5


async def main(argv=None):
    return await provider_main(
        argv,
        default_service=DEFAULT_SERVICE,
        default_skill_source="mounted",
        default_skill_refresh_interval=DEFAULT_REFRESH_INTERVAL,
    )


if __name__ == "__main__":
    asyncio.run(main())
