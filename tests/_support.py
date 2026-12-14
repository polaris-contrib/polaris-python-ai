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

import io
import time
import zipfile
from types import SimpleNamespace

from polaris.pkg.model.core import ServiceKey
from polaris.pkg.model.server import InstanceRegisterResponse
from polaris.pkg.model.service import Instance, ServiceInstances
from polarismesh_specification.api.v1.service_manage import service_pb2


class _FakeUpdateTask:
    def __init__(self, engine):
        self.engine = engine
        self.cache_obj = SimpleNamespace()

    @property
    def last_update_time(self):
        return self.engine.remote_updated_at


class _FakeUpdateTasks:
    def __init__(self, engine):
        self.engine = engine

    def get(self, key, default=None):
        task = _FakeUpdateTask(self.engine)
        task.cache_obj.remote_updated = self.engine.remote_updated
        return task


class FakeContext:
    def __init__(self, engine):
        self.engine = engine
        self.destroyed = False
        self.client_id = "fake-client"

    def get_engine(self):
        return self.engine

    def get_client_id(self):
        return self.client_id

    def is_destroy(self):
        return self.destroyed

    def destroy(self):
        self.destroyed = True


class FakeEngine:
    def __init__(self):
        self.pages = []
        self.downloads = {}
        self.snapshot = snapshot()
        self.skill_calls = []
        self.discovery_calls = []
        self.register_calls = []
        self.deregister_calls = []
        self.register_failure_at = None
        self.deregister_failures = set()
        self.discovery_error = None
        self.remote_updated = True
        self.remote_updated_at = int(time.time() * 1000)
        self.confirm_remote = True
        self.update_task_set = _FakeUpdateTasks(self)

    async def async_skill_call(self, method, request):
        self.skill_calls.append((method, request))
        if method == "list_skills":
            result = self.pages.pop(0)
        else:
            result = self.downloads[(request.name, request.version)]
        if isinstance(result, BaseException):
            raise result
        return result

    async def async_get_all_instances(self, request):
        self.discovery_calls.append(request)
        return self.snapshot

    def sync_get_healthy_instances(self, request):
        self.discovery_calls.append(request)
        if self.discovery_error:
            raise self.discovery_error
        if self.snapshot.is_loaded_from_file():
            self.remote_updated = False
        elif self.confirm_remote:
            self.remote_updated = True
            self.remote_updated_at = int(time.time() * 1000)
        return self.snapshot

    def sync_register(self, request):
        self.register_calls.append(request)
        if len(self.register_calls) == self.register_failure_at:
            raise RuntimeError("registration failed")
        return InstanceRegisterResponse(f"id-{len(self.register_calls)}")

    def sync_deregister(self, request):
        self.deregister_calls.append(request)
        if request.instance_id in self.deregister_failures:
            raise RuntimeError("deregistration failed")


def snapshot(instances=(), mounts=(), *, offline=False, name="weather-agent"):
    service = service_pb2.Service(service_status=service_pb2.OFFLINE if offline else service_pb2.NORMAL)
    service.namespace.value = "default"
    service.name.value = name
    for name, version, identity in mounts:
        meta = service.extended_metadata.add(type=service_pb2.ExtendedMetadata.EXTENDED_METADATA_SKILL)
        meta.agent_skill.name = name
        meta.agent_skill.version = version
        meta.agent_skill.id = identity
    return ServiceInstances(service=service, instances=list(instances))


def instance(
    host,
    payload,
    *,
    version="1.0",
    a2a_version="1.0",
    healthy=True,
    isolated=False,
    name="weather-agent",
):
    raw = service_pb2.Instance()
    raw.id.value = host
    raw.host.value = host
    raw.port.value = 8080
    raw.version.value = version
    raw.healthy.value = healthy
    raw.isolate.value = isolated
    raw.metadata["ai-agent-name"] = name
    raw.metadata["ai-agent-card"] = payload
    raw.metadata["ai-a2a-version"] = a2a_version
    return Instance(raw, ServiceKey("default", name))


def skill_zip(root="", *, name="weather", extra=None, markdown=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(root + "SKILL.md", markdown or (
            f"---\nname: {name}\ndescription: Weather lookup\n---\nUse weather.txt.\n"
        ))
        archive.writestr(root + "weather.txt", "weather reference")
        if extra:
            archive.writestr(*extra)
    return stream.getvalue()
