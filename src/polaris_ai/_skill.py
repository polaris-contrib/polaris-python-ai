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

"""Framework-independent published and mounted Polaris Skills."""

import asyncio
import io
import re
import shutil
import stat
import tempfile
import time
import weakref
import zipfile
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from threading import RLock
from typing import Generic, TypeVar

import frontmatter
import yaml
from polaris.api.consumer import ConsumerAPI
from polaris.api.skill import SkillAPI
from polaris.pkg.model.error import ServerCode
from polaris.pkg.model.service import ExtendedMetadata, GetAllInstancesRequest
from polaris.pkg.model.skill import SkillDownloadRequest, SkillListRequest

from polaris_ai._async import await_completion
from polaris_ai.log import get_ai_logger
from polaris_ai.metrics import get_ai_metrics

_MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
_MAX_ARCHIVE_FILES = 2048


def _remove_skill_directory(directory: str):
    """Delete one materialized install after its last Skill object is released."""
    import shutil

    shutil.rmtree(directory, ignore_errors=True)


@dataclass(frozen=True)
class PolarisSkillRepositoryInfo:
    """Read-only repository identity exposed to framework integrations."""

    type: str
    location: str
    writeable: bool = False


class PolarisSkillNotFoundError(LookupError):
    """The requested Skill does not exist in the selected Polaris repository."""


class PolarisSkillLoadError(RuntimeError):
    """A configured Skill batch exceeded its failure threshold."""


@dataclass(frozen=True)
class _InstallMeta:
    """Local installation facts used to detect missing or stale assets."""

    directory: Path
    version: str
    installed_at: float
    loaded_from_file: bool


@dataclass(frozen=True)
class PolarisSkill:
    """A validated installation of one Polaris Skill."""

    resource_name: str
    version: str
    name: str
    description: str
    dir: str
    markdown: str
    updated_at: float


SkillT = TypeVar("SkillT")


class SkillRepository(Generic[SkillT]):
    """Load published skills, or only skills mounted on ``service_name``.

    The supplied SDKContext is borrowed. Extracted assets live while a Skill
    object is referenced and are removed after its last reference is released;
    ``close`` still removes every remaining install. Persistent offline backups
    remain the responsibility of the SDK SkillAPI. ``refresh_interval`` is in
    seconds and request ``timeout`` is in milliseconds.
    """

    def __init__(
        self,
        sdk_context,
        namespace: str = "default",
        *,
        service_name: str = "",
        version: str = "",
        names: Sequence[str] = (),
        list_limit: int = 50,
        max_skills: int = 100,
        refresh_interval: float = 30.0,
        timeout: int = 0,
        failure_threshold: int | None = None,
        cache_max_age: float = 0.0,
        logger=None,
        metrics=None,
    ):
        if sdk_context is None or sdk_context.is_destroy():
            raise ValueError("An active SDKContext is required")
        if (type(list_limit) is not int or list_limit <= 0
                or type(max_skills) is not int or max_skills <= 0):
            raise ValueError("list_limit and max_skills must be positive integers")
        if not isinstance(refresh_interval, (int, float)) or refresh_interval < 0:
            raise ValueError("refresh_interval must be nonnegative")
        if type(timeout) is not int or timeout < 0:
            raise ValueError("timeout must be a nonnegative integer")
        if failure_threshold is not None and (
            type(failure_threshold) is not int or failure_threshold < 0
        ):
            raise ValueError("failure_threshold must be None or a nonnegative integer")
        if not isinstance(cache_max_age, (int, float)) or cache_max_age < 0:
            raise ValueError("cache_max_age must be nonnegative")
        if isinstance(names, str) or any(not isinstance(n, str) or not n.strip() for n in names):
            raise ValueError("names must be a sequence of nonempty skill names")
        if service_name and names:
            raise ValueError("names cannot be combined with service_name")
        self.namespace = namespace.strip() or "default"
        self.service_name = service_name.strip()
        self.version = version.strip()
        self.names = tuple(n.strip() for n in names)
        self.list_limit = list_limit
        self.max_skills = max_skills
        self.refresh_interval = refresh_interval
        self.timeout = timeout
        self.failure_threshold = failure_threshold
        self.cache_max_age = float(cache_max_age)
        self.logger = logger if logger is not None else get_ai_logger("skill")
        self.metrics = metrics if metrics is not None else get_ai_metrics()
        self._context = sdk_context
        self._skill_api = SkillAPI(sdk_context)
        self._consumer = ConsumerAPI(sdk_context)
        self._refs: tuple[tuple[str, str], ...] = ()
        self._refreshed_at: float | None = None
        self._cache: dict[tuple[str, str], SkillT] = {}
        self._install_meta: dict[tuple[str, str], _InstallMeta] = {}
        self._active_versions: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self._requested_versions: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._lock = asyncio.Lock()
        self._files_lock = RLock()
        self._directory: tempfile.TemporaryDirectory | None = None
        self._closed = False

    def _check_open(self):
        if self._closed or self._context.is_destroy():
            raise RuntimeError("Skill loader or SDKContext is closed")

    @property
    def repository_type(self) -> str:
        return "polaris-mounted" if self.service_name else "polaris"

    @property
    def source(self) -> str:
        if self.service_name:
            return f"polaris-mounted:{self.namespace}/{self.service_name}"
        return f"polaris:{self.namespace}"

    @property
    def location(self) -> str:
        if self.service_name:
            return f"namespace:{self.namespace}/{self.service_name}"
        return f"namespace:{self.namespace}"

    def is_writeable(self) -> bool:
        return False

    def get_repository_info(self) -> PolarisSkillRepositoryInfo:
        return PolarisSkillRepositoryInfo(
            type=self.repository_type,
            location=self.location,
            writeable=self.is_writeable(),
        )

    async def list_skills(self) -> list[SkillT]:
        """Return installed Skills; failed downloads are skipped and retried later."""
        async with self._lock:
            self._check_open()
            self.logger.debug(
                "Listing Polaris Skills: namespace=%s mounted=%s",
                self.namespace, bool(self.service_name),
            )
            await self._refresh_refs()
            self._check_open()
            result = []
            failures = []
            for name, version in self._refs:
                try:
                    result.append(await self._load_skill(name, version))
                except Exception as error:
                    self._check_open()
                    failures.append(error)
                    self.metrics.inc(
                        "skill_load_failure_total",
                        namespace=self.namespace,
                        skill=name,
                        reason=type(error).__name__,
                    )
                    self.logger.warning_throttled(
                        ("load", name, version),
                        "Failed to load skill %s/%s: %s", self.namespace, name, error,
                    )
                    if (self.failure_threshold is not None
                            and len(failures) > self.failure_threshold):
                        raise PolarisSkillLoadError(
                            f"Skill batch for {self.namespace} exceeded its "
                            f"failure threshold ({self.failure_threshold})"
                        ) from error
            if self.failure_threshold is not None and failures and not result:
                raise PolarisSkillLoadError(
                    f"Failed to load every Skill in {self.namespace} "
                    f"({len(failures)} failures)"
                ) from failures[-1]
            self.logger.debug(
                "Listed Polaris Skills: namespace=%s requested=%d loaded=%d",
                self.namespace, len(self._refs), len(result),
            )
            self._prune_cache(prune_active=True)
            return result

    async def async_get_skill(self, name: str, *, version: str | None = None) -> SkillT:
        """Load one skill; mounted loaders only accept names in the current mount table."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Skill name is required")
        name = name.strip()
        async with self._lock:
            self._check_open()
            resolved = self.version if version is None else version.strip()
            self.logger.debug(
                "Loading Polaris Skill: namespace=%s name=%s version=%s",
                self.namespace, name, resolved,
            )
            if self.service_name:
                await self._refresh_refs()
                mounts = dict(self._refs)
                if name not in mounts:
                    raise LookupError(f"Skill {name!r} is not mounted on {self.service_name!r}")
                resolved = mounts[name]
            skill = await self._load_skill(name, resolved)
            if resolved:
                requested = (name, resolved)
                self._requested_versions.pop(requested, None)
                self._requested_versions[requested] = None
                while len(self._requested_versions) > self.max_skills:
                    self._requested_versions.popitem(last=False)
            self._prune_cache()
            return skill

    async def async_list_skill_names(self) -> list[str]:
        """Refresh repository references and return names without downloading ZIPs."""
        async with self._lock:
            self._check_open()
            await self._refresh_refs()
            self._check_open()
            return [name for name, _ in self._refs]

    async def async_skill_exists(self, name: str) -> bool:
        """Check whether a Skill is available in the selected repository."""
        if not isinstance(name, str) or not name.strip():
            return False
        name = name.strip()
        if self.service_name:
            async with self._lock:
                self._check_open()
                await self._refresh_refs()
                self._check_open()
                return name in dict(self._refs)
        try:
            await self.async_get_skill(name)
        except Exception:
            return False
        return True

    async def _refresh_refs(self):
        previous = self._refs
        if self.names:
            refs = tuple((name, self.version) for name in self.names)
            if refs != previous:
                self.logger.info(
                    "Configured Polaris Skill references changed: namespace=%s count=%d",
                    self.namespace, len(refs),
                )
                self.logger.debug("Configured Polaris Skill references: %s", refs)
            self._refs = refs
            return
        if (self._refreshed_at is not None
                and time.monotonic() - self._refreshed_at < self.refresh_interval
                and (not self.service_name or self._refs)):
            self.logger.debug(
                "Reusing Polaris Skill reference cache: namespace=%s count=%d",
                self.namespace, len(self._refs),
            )
            return
        refs = await self._mounted_refs() if self.service_name else await self._published_refs()
        self._check_open()
        self._refs = tuple(refs)
        self._refreshed_at = time.monotonic()
        if self._refs != previous:
            self.logger.info(
                "Polaris Skill references changed: namespace=%s mounted=%s before=%d after=%d",
                self.namespace, bool(self.service_name), len(previous), len(self._refs),
            )
            self.logger.debug("Polaris Skill references: %s", self._refs)

    async def _published_refs(self):
        refs = []
        offset = 0
        while len(refs) < self.max_skills:
            response = await self._skill_api.async_list_skills(SkillListRequest(
                namespace=self.namespace, offset=offset, limit=self.list_limit, timeout=self.timeout,
            ))
            if response is None or response.code not in (0, 200000):
                raise RuntimeError("Failed to list skills from Polaris")
            resources = response.resources
            self.logger.debug(
                "Listed Polaris Skill page: namespace=%s offset=%d limit=%d "
                "total=%s returned=%d",
                self.namespace, offset, self.list_limit,
                getattr(response, "total", None), len(resources or ()),
            )
            if not resources:
                break
            for resource in resources:
                if resource is None or not resource.name.strip():
                    continue
                active = resource.version_info.active_version if resource.version_info else ""
                refs.append((resource.name, self.version or active or ""))
                if len(refs) >= self.max_skills:
                    break
            offset += self.list_limit
            if len(resources) < self.list_limit or offset >= response.total:
                break
        return refs

    async def _mounted_refs(self):
        response = await self._consumer.async_get_all_instances(GetAllInstancesRequest(
            namespace=self.namespace, service=self.service_name, timeout=self.timeout,
        ))
        refs = {}
        if response is None:
            return []
        for meta in response.get_extended_metadata():
            if meta.type != ExtendedMetadata.SKILL or meta.agent_skill is None:
                continue
            skill = meta.agent_skill
            raw = skill.name if skill.name.strip() else skill.id
            namespace, separator, name = raw.partition(":")
            if not separator or not namespace.strip() or not name.strip():
                self.logger.warning_throttled(
                    ("invalid-mount", raw),
                    "Invalid mounted skill identity: %r", raw,
                )
                continue
            if namespace.strip() != self.namespace:
                self.logger.warning_throttled(
                    ("mount-namespace", raw),
                    "Skipping mounted skill %s outside namespace %s", raw, self.namespace,
                )
                continue
            refs.setdefault(name.strip(), skill.version.strip() or self.version)
        return list(refs.items())

    async def _load_skill(self, name, version):
        self._check_open()
        fixed_key = (name, version) if version else None
        if fixed_key is not None and fixed_key in self._cache:
            usable = await await_completion(
                asyncio.to_thread(self._installed_valid, fixed_key),
            )
            if usable:
                meta = self._install_meta[fixed_key]
                if not meta.loaded_from_file and not self._installation_expired(meta):
                    self.logger.debug(
                        "Using cached Polaris Skill: name=%s version=%s installedAt=%.0f",
                        name, version, meta.installed_at,
                    )
                    return self._cache[fixed_key]
                self.logger.debug(
                    "Refreshing Polaris Skill: name=%s version=%s age=%.1fs offline=%s",
                    name, version, time.time() - meta.installed_at, meta.loaded_from_file,
                )
            else:
                self.logger.warning_throttled(
                    ("repair", name, version),
                    "Cached Skill %s/%s is missing or damaged; reinstalling",
                    name, version,
                )
            try:
                return await self._download(
                    name, version, fixed_key, force=True, valid_installation=usable,
                )
            except Exception:
                self._check_open()
                if usable:
                    self.logger.warning_throttled(
                        ("keep-stale", name, version),
                        "Keeping the last installed Skill %s/%s after refresh failure",
                        name, version,
                    )
                    return self._cache[fixed_key]
                raise
        try:
            return await self._download(name, version, fixed_key)
        except PolarisSkillNotFoundError:
            raise
        except Exception:
            self._check_open()
            if fixed_key is not None:
                # An explicit version must never resolve to a different active
                # version. Same-version stale installs are handled above.
                raise
            fallback_key = self._active_versions.get(name)
            if fallback_key is None or fallback_key not in self._cache:
                raise
            usable = await await_completion(
                asyncio.to_thread(self._installed_valid, fallback_key),
            )
            if not usable:
                raise
            self.logger.warning_throttled(
                ("keep-active", name, fallback_key[1]),
                "Keeping the last installed active Skill %s/%s after refresh failure",
                name, fallback_key[1],
            )
            return self._cache[fallback_key]

    def _installed_valid(self, key):
        meta = self._install_meta.get(key)
        if meta is None:
            return False
        try:
            markdown = meta.directory / "SKILL.md"
            if not markdown.is_file():
                return False
            content = frontmatter.loads(markdown.read_text(encoding="utf-8-sig"))
            return bool(content.get("name") and content.get("description"))
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            return False

    def _remember_active(self, name, fixed_key, cache_key):
        if fixed_key is None and cache_key is not None:
            self._active_versions.pop(name, None)
            self._active_versions[name] = cache_key

    def _prune_cache(self, *, prune_active=False):
        """Keep current references and one active fallback per Skill name."""
        if prune_active:
            current_names = {name for name, _ in self._refs}
            for name in tuple(self._active_versions):
                if name not in current_names:
                    del self._active_versions[name]
        while len(self._active_versions) > self.max_skills:
            self._active_versions.popitem(last=False)

        keep = set(self._active_versions.values())
        keep.update(self._requested_versions)
        for name, version in self._refs:
            keep.update(
                key for key in self._cache
                if key[0] == name and (not version or key[1] == version)
            )
        for key in tuple(self._cache):
            if key in keep:
                continue
            del self._cache[key]
            self._install_meta.pop(key, None)

    def _installation_expired(self, meta: _InstallMeta) -> bool:
        return self.cache_max_age > 0 and time.time() - meta.installed_at > self.cache_max_age

    async def _download(
        self, name, version, fixed_key, *, force=False, valid_installation=None,
    ):
        self.logger.debug(
            "Downloading Polaris Skill: namespace=%s name=%s version=%s",
            self.namespace, name, version or "<active>",
        )
        response = await self._skill_api.async_download_skill(SkillDownloadRequest(
            namespace=self.namespace, name=name, version=version, timeout=self.timeout, format="zip",
        ))
        if response is None:
            raise RuntimeError(f"Failed to download skill {name!r}")
        if response.code == ServerCode.NotFoundResource:
            raise PolarisSkillNotFoundError(
                f"Skill {name!r} was not found in {self.namespace!r}"
            )
        if response.code not in (0, ServerCode.ExecuteSuccess):
            detail = f", info={response.info!r}" if response.info else ""
            raise RuntimeError(
                f"Failed to download skill {name!r} (code={response.code}{detail})"
            )
        actual_version = response.version if isinstance(response.version, str) else ""
        actual_version = actual_version.strip()
        if version and actual_version and actual_version != version:
            raise PolarisSkillLoadError(
                f"Skill {name!r} returned version {actual_version!r}, expected {version!r}",
            )
        data = response.data or b""
        loaded_from_file = bool(getattr(response, "loaded_from_file", False))
        self.logger.debug(
            "Downloaded Polaris Skill: name=%s requestedVersion=%s actualVersion=%s "
            "bytes=%d offlineArchive=%s",
            name, version or "<active>", actual_version or "<unknown>",
            len(data), loaded_from_file,
        )
        if fixed_key is not None:
            cache_key = fixed_key
        else:
            cache_key = (name, actual_version) if actual_version else None
        meta = self._install_meta.get(cache_key)
        if meta is not None:
            if valid_installation is None:
                valid_installation = await await_completion(
                    asyncio.to_thread(self._installed_valid, cache_key),
                )
            # Offline data can repair missing assets but never replaces valid
            # ones or extends their refresh interval. Conversely, an online
            # response replaces an offline installation even within that interval.
            if valid_installation and (loaded_from_file or (
                not force and not meta.loaded_from_file and not self._installation_expired(meta)
            )):
                self.logger.debug(
                    "Reusing materialized Polaris Skill: name=%s version=%s",
                    name, actual_version or version,
                )
                self._remember_active(name, fixed_key, cache_key)
                return self._cache[cache_key]
            force = True
        try:
            if not data:
                raise RuntimeError(f"Failed to download skill {name!r} (empty ZIP)")
            # Publish only a fully extracted and validated replacement.
            skill = await await_completion(asyncio.to_thread(
                self._materialize, cache_key, data, actual_version,
                loaded_from_file, force, name,
            ))
            self._remember_active(name, fixed_key, cache_key)
            return skill
        except Exception:
            self._check_open()
            if not valid_installation:
                raise
            self.logger.warning_throttled(
                ("keep-stale", name, version),
                "Keeping the last installed Skill %s/%s after an invalid replacement",
                name, actual_version or version,
            )
            self._remember_active(name, fixed_key, cache_key)
            return self._cache[cache_key]

    def _materialize(self, key, data, version="", loaded_from_file=False, replace=False,
                     resource_name=""):
        with self._files_lock:
            self._check_open()
            if (not replace and key is not None and key in self._cache
                    and self._installed_valid(key)):
                return self._cache[key]
            if self._directory is None:
                self._directory = tempfile.TemporaryDirectory(prefix="polaris-ai-skills-")
            directory = Path(tempfile.mkdtemp(dir=self._directory.name))
            try:
                root = _extract_archive(data, directory)
                markdown_path = root / "SKILL.md"
                content = frontmatter.loads(markdown_path.read_text(encoding="utf-8-sig"))
                name = content.get("name")
                description = content.get("description")
                if not name or not description:
                    raise ValueError("SKILL.md requires name and description front matter")
                skill = self._create_skill(PolarisSkill(
                    resource_name=resource_name, version=version or (key[1] if key else ""),
                    name=str(name), description=str(description), dir=str(root),
                    markdown=content.content, updated_at=markdown_path.stat().st_mtime,
                ))
                try:
                    weakref.finalize(skill, _remove_skill_directory, skill.dir)
                except TypeError:
                    self.logger.debug(
                        "Skill type does not support weak references: %s",
                        type(skill).__name__,
                    )
                if key is not None:
                    self._cache[key] = skill
                    self._install_meta[key] = _InstallMeta(
                        directory=Path(skill.dir),
                        version=version,
                        installed_at=time.time(),
                        loaded_from_file=loaded_from_file,
                    )
                self.logger.debug(
                    "Materialized Polaris Skill: name=%s version=%s directory=%s "
                    "offlineArchive=%s",
                    skill.name, version or "<unknown>", skill.dir, loaded_from_file,
                )
                return skill
            except BaseException:
                shutil.rmtree(directory)
                raise

    def _create_skill(self, skill: PolarisSkill) -> SkillT:
        raise NotImplementedError

    def close(self):
        """Remove this loader's temporary assets without destroying the borrowed SDKContext."""
        with self._files_lock:
            self._closed = True
            self.logger.debug(
                "Closing Polaris Skill loader: namespace=%s cached=%d",
                self.namespace, len(self._cache),
            )
            self._cache.clear()
            self._install_meta.clear()
            self._refs = ()
            if self._directory is not None:
                self._directory.cleanup()
                self._directory = None

    async def async_close(self):
        await await_completion(self._close_async())

    async def _close_async(self):
        async with self._lock:
            await asyncio.to_thread(self.close)

    def __enter__(self):
        self._check_open()
        return self

    def __exit__(self, *_):
        self.close()

    async def __aenter__(self):
        self._check_open()
        return self

    async def __aexit__(self, *_):
        await self.async_close()


def _extract_archive(data: bytes, directory: Path) -> Path:
    if len(data) > _MAX_ARCHIVE_BYTES:
        raise ValueError("Skill ZIP exceeds the 64 MiB limit")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > _MAX_ARCHIVE_FILES:
            raise ValueError("Skill ZIP exceeds the 2048 entry limit")
        if sum(entry.file_size for entry in entries) > _MAX_ARCHIVE_BYTES:
            raise ValueError("Expanded Skill ZIP exceeds the 64 MiB limit")
        paths = []
        seen = set()
        for entry in entries:
            raw = entry.orig_filename
            path = PurePosixPath(raw)
            mode = stat.S_IFMT(entry.external_attr >> 16)
            if ("\x00" in raw or "\\" in raw or path.is_absolute() or ".." in path.parts
                    or re.match(r"^[A-Za-z]:", raw) or not path.parts
                    or mode not in (0, stat.S_IFREG, stat.S_IFDIR)):
                raise ValueError(f"Unsafe Skill ZIP entry: {raw!r}")
            canonical = path.as_posix().casefold()
            if canonical in seen:
                raise ValueError(f"Duplicate Skill ZIP entry: {raw!r}")
            seen.add(canonical)
            paths.append((entry, path))
        definitions = [path for entry, path in paths
                       if not entry.is_dir() and path.name == "SKILL.md"]
        if len(definitions) != 1 or len(definitions[0].parts) > 2:
            raise ValueError("Skill ZIP must contain one root or top-level directory SKILL.md")
        root = definitions[0].parent
        if root.parts and any(not path.is_relative_to(root) for _, path in paths):
            raise ValueError("All Skill ZIP assets must be under the same skill root")
        for entry, path in paths:
            target = directory.joinpath(*path.parts)
            if entry.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
        return directory.joinpath(*root.parts)
