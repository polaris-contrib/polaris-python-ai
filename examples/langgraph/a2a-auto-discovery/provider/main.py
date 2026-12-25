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

"""Serve a LangGraph graph as an A2A Agent for automatic-discovery verification."""

import asyncio

from examples.langgraph.a2a.provider.main import run
from examples.langgraph.a2a.provider.server import create_server


async def main(argv=None):
    return await run(
        argv,
        default_service="order-status",
        entry=__file__,
        server_factory=create_server,
    )


if __name__ == "__main__":
    asyncio.run(main())
