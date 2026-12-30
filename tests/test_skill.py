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

import asyncio
import gc
import io
import shutil
import stat
import time
import zipfile
from pathlib import Path
from threading import Event
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import pytest

pytest.importorskip("agentscope.skill")

from agentscope.skill import SkillLoaderBase
from agentscope.tool import Toolkit
from polaris.pkg.model.skill import (
    SkillDownloadResponse,
    SkillListResponse,
    SkillResource,
    SkillVersionInfo,
)

from polaris_ai.agentscope import (
    PolarisSkillLoader,
    PolarisSkillLoadError,
    PolarisSkillNotFoundError,
    PolarisSkillRepositoryInfo,
)
from tests._support import FakeContext, FakeEngine, skill_zip, snapshot


class SkillTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = FakeEngine()
        self.context = FakeContext(self.engine)
        self.loaders = []

    def tearDown(self):
        for loader in self.loaders:
            loader.close()

    def loader(self, **kwargs):
        loader = PolarisSkillLoader(self.context, **kwargs)
        self.loaders.append(loader)
        return loader

    def download(self, name="weather", version="v1", data=None):
        self.engine.downloads[(name, version)] = SkillDownloadResponse(
            version=version, content_type="application/zip", data=data or skill_zip(name=name),
        )

    def resources(self, *names):
        return [SkillResource(name=n, version_info=SkillVersionInfo(active_version="v1"))
                for n in names]

    async def test_native_toolkit_loads_assets_and_version_cache(self):
        self.engine.pages = [SkillListResponse(total=1, resources=self.resources("weather"))]
        self.download()
        loader = self.loader()
        self.assertIsInstance(loader, SkillLoaderBase)
        toolkit = Toolkit(skills_or_loaders=[loader])
        instructions = await toolkit.get_skill_instructions()
        self.assertIn("weather", instructions)
        first = (await loader.list_skills())[0]
        second = (await loader.list_skills())[0]
        self.assertIs(first, second)
        self.assertEqual("Use weather.txt.", first.markdown.strip())
        self.assertEqual("weather reference", (Path(first.dir) / "weather.txt").read_text())
        self.assertEqual(["list_skills", "download_skill"], [m for m, _ in self.engine.skill_calls])
        self.assertEqual("zip", self.engine.skill_calls[1][1].format)

    async def test_pagination_caps_and_fixed_version_wins(self):
        self.engine.pages = [
            SkillListResponse(total=5, resources=self.resources("a", "b")),
            SkillListResponse(total=5, resources=self.resources("c", "d")),
        ]
        for name in "abc":
            self.download(name, "fixed")
        result = await self.loader(version="fixed", list_limit=2, max_skills=3).list_skills()
        self.assertEqual(["a", "b", "c"], [s.name for s in result])
        calls = [r for m, r in self.engine.skill_calls if m == "list_skills"]
        self.assertEqual([0, 2], [r.offset for r in calls])
        self.assertEqual([2, 2], [r.limit for r in calls])

    async def test_list_skill_names_does_not_download_archives(self):
        self.engine.pages = [
            SkillListResponse(total=3, resources=self.resources("weather", "search", "sql")),
        ]
        loader = self.loader()
        self.assertEqual(["weather", "search", "sql"], await loader.async_list_skill_names())
        self.assertEqual(
            ["list_skills"], [method for method, _ in self.engine.skill_calls]
        )

    async def test_list_ttl_refreshes_and_loads_new_active_version(self):
        resource1 = self.resources("weather")
        resource2 = [SkillResource(name="weather", version_info=SkillVersionInfo(active_version="v2"))]
        self.engine.pages = [SkillListResponse(1, resource1), SkillListResponse(1, resource2)]
        self.download()
        self.download(version="v2")
        loader = self.loader()
        with patch("polaris_ai._skill.time.monotonic", return_value=10):
            first = (await loader.list_skills())[0]
        with patch("polaris_ai._skill.time.monotonic", return_value=39):
            self.assertIs(first, (await loader.list_skills())[0])
        with patch("polaris_ai._skill.time.monotonic", return_value=40):
            self.assertIsNot(first, (await loader.list_skills())[0])

    async def test_configured_names_skip_list_and_active_key_is_distinct(self):
        self.download(version="")
        self.download(version="v1")
        loader = self.loader(names=["weather"])
        active = (await loader.list_skills())[0]
        fixed = await loader.async_get_skill("weather", version="v1")
        self.assertIsNot(active, fixed)
        self.assertEqual(["download_skill", "download_skill"], [m for m, _ in self.engine.skill_calls])

    async def test_empty_version_follows_server_active_version_updates(self):
        self.engine.downloads[("weather", "")] = SkillDownloadResponse(
            version="v1",
            content_type="application/zip",
            data=skill_zip(root="weather/", markdown=(
                "---\nname: weather\ndescription: version-v1\n---\nUse weather.txt.\n"
            )),
        )
        loader = self.loader(names=["weather"], refresh_interval=0, max_skills=1)
        first = (await loader.list_skills())[0]
        first_directory = Path(first.dir)
        first_install = first_directory.parent
        self.assertEqual("version-v1", first.description)

        self.engine.downloads[("weather", "")] = SkillDownloadResponse(
            version="v2",
            content_type="application/zip",
            data=skill_zip(markdown=(
                "---\nname: weather\ndescription: version-v2\n---\nUse weather.txt.\n"
            )),
        )
        second = (await loader.list_skills())[0]
        self.assertIsNot(first, second)
        self.assertEqual("version-v2", second.description)
        self.assertEqual([("weather", "v2")], list(loader._cache))
        self.assertEqual([("weather", "v2")], list(loader._install_meta))
        self.assertTrue(first_directory.exists())
        del first
        gc.collect()
        self.assertFalse(first_install.exists())
        downloads = [request for method, request in self.engine.skill_calls
                     if method == "download_skill"]
        self.assertEqual(2, len(downloads))
        self.assertEqual(["", ""], [request.version for request in downloads])

    async def test_version_change_prunes_old_install_after_last_reference(self):
        self.engine.pages = [
            SkillListResponse(1, self.resources("weather")),
            SkillListResponse(
                1,
                [SkillResource(name="weather", version_info=SkillVersionInfo(active_version="v2"))],
            ),
        ]
        self.download()
        self.download(version="v2")
        loader = self.loader(refresh_interval=0)

        first = (await loader.list_skills())[0]
        first_directory = Path(first.dir)
        second = (await loader.list_skills())[0]

        self.assertIsNot(first, second)
        self.assertEqual([("weather", "v2")], list(loader._cache))
        self.assertTrue(first_directory.exists())
        del first
        gc.collect()
        self.assertFalse(first_directory.exists())

    async def test_same_version_refresh_removes_replaced_install(self):
        self.download()
        loader = self.loader(names=["weather"], version="v1", cache_max_age=5)
        first = (await loader.list_skills())[0]
        first_directory = Path(first.dir)
        self.download(version="v1", data=skill_zip(markdown=(
            "---\nname: weather\ndescription: refreshed\n---\nUse weather.txt.\n"
        )))
        with patch("polaris_ai._skill.time.time", return_value=time.time() + 6):
            second = (await loader.list_skills())[0]

        self.assertIsNot(first, second)
        self.assertEqual("refreshed", second.description)
        del first
        gc.collect()
        self.assertFalse(first_directory.exists())

    async def test_explicit_versions_keep_a_bounded_lru_cache(self):
        loader = self.loader(max_skills=2)
        for version in ("v1", "v2", "v3"):
            self.download(version=version)

        first = await loader.async_get_skill("weather", version="v1")
        first_directory = Path(first.dir)
        second = await loader.async_get_skill("weather", version="v2")
        third = await loader.async_get_skill("weather", version="v3")

        self.assertEqual(
            [("weather", "v2"), ("weather", "v3")],
            list(loader._cache),
        )
        self.assertIs(second, await loader.async_get_skill("weather", version="v2"))
        del first
        gc.collect()
        self.assertFalse(first_directory.exists())
        self.assertIs(third, loader._cache[("weather", "v3")])

    async def test_mounted_names_parse_first_colon_and_keep_first_version(self):
        self.engine.snapshot = snapshot(mounts=[
            ("default:weather:city", "mounted", ""),
            ("default:weather:city", "duplicate", ""),
            ("other:weather", "v1", ""),
            ("invalid", "v1", ""),
            ("", "", "default:fallback"),
        ])
        self.download("weather:city", "mounted")
        self.download("fallback", "fixed")
        loader = self.loader(service_name="weather-agent", version="fixed")
        self.assertEqual(["weather:city", "fallback"], [s.name for s in await loader.list_skills()])
        await loader.list_skills()
        self.assertEqual(1, len(self.engine.discovery_calls))
        self.assertFalse(any(m == "list_skills" for m, _ in self.engine.skill_calls))
        with self.assertRaises(LookupError):
            await loader.async_get_skill("unmounted")

    async def test_mounted_skill_exists_checks_metadata_without_download(self):
        self.engine.snapshot = snapshot(mounts=[("default:weather", "mounted", "")])
        loader = self.loader(service_name="weather-agent")
        self.assertTrue(await loader.async_skill_exists("weather"))
        self.assertFalse(await loader.async_skill_exists("missing"))
        self.assertEqual(1, len(self.engine.discovery_calls))
        self.assertEqual([], self.engine.skill_calls)

    async def test_empty_mounts_are_requeried_and_empty_published_list_is_cached(self):
        loader = self.loader(service_name="weather-agent")
        self.assertEqual([], await loader.list_skills())
        self.assertEqual([], await loader.list_skills())
        self.assertEqual(2, len(self.engine.discovery_calls))
        self.engine.pages = [SkillListResponse(0, [])]
        published = self.loader()
        self.assertEqual([], await published.list_skills())
        self.assertEqual([], await published.list_skills())
        self.assertEqual(1, len(self.engine.skill_calls))

    async def test_failed_list_does_not_cache_or_fallback_to_old_refs(self):
        self.engine.pages = [RuntimeError("offline"), SkillListResponse(0, [])]
        loader = self.loader()
        with self.assertRaisesRegex(RuntimeError, "offline"):
            await loader.list_skills()
        self.assertEqual([], await loader.list_skills())
        self.assertEqual(2, len(self.engine.skill_calls))

    async def test_failed_download_is_skipped_and_retried(self):
        self.engine.downloads[("weather", "v1")] = RuntimeError("download offline")
        loader = self.loader(names=["weather"], version="v1")
        self.assertEqual([], await loader.list_skills())
        self.download()
        self.assertEqual("weather", (await loader.list_skills())[0].name)
        self.assertEqual(2, len(self.engine.skill_calls))

    async def test_cached_skill_directory_missing_is_reinstalled(self):
        self.download()
        loader = self.loader(names=["weather"], version="v1")
        first = (await loader.list_skills())[0]
        shutil.rmtree(first.dir)
        second = (await loader.list_skills())[0]
        self.assertIsNot(first, second)
        self.assertTrue((Path(second.dir) / "SKILL.md").is_file())
        self.assertEqual(2, len([
            request for method, request in self.engine.skill_calls
            if method == "download_skill"
        ]))

    async def test_cached_skill_corrupt_markdown_is_reinstalled(self):
        self.download()
        loader = self.loader(names=["weather"], version="v1")
        first = (await loader.list_skills())[0]
        (Path(first.dir) / "SKILL.md").write_text("not front matter", encoding="utf-8")
        second = (await loader.list_skills())[0]
        self.assertIsNot(first, second)
        self.assertEqual("Weather lookup", second.description)

    async def test_cache_max_age_refreshes_and_keeps_stale_skill_on_failure(self):
        self.download()
        loader = self.loader(names=["weather"], version="v1", cache_max_age=10)
        first = (await loader.list_skills())[0]
        self.engine.downloads[("weather", "v1")] = RuntimeError("offline")
        with patch("polaris_ai._skill.time.time", return_value=time.time() + 11):
            self.assertIs(first, (await loader.list_skills())[0])
        self.download(version="v1", data=skill_zip(markdown=(
            "---\nname: weather\ndescription: refreshed\n---\nUse weather.txt.\n"
        )))
        with patch("polaris_ai._skill.time.time", return_value=time.time() + 12):
            second = (await loader.list_skills())[0]
        self.assertIsNot(first, second)
        self.assertEqual("refreshed", second.description)

    async def test_active_version_refreshes_a_same_version_install_after_cache_max_age(self):
        resource = SkillResource(
            name="weather", version_info=SkillVersionInfo(active_version=""),
        )
        self.engine.pages = [SkillListResponse(1, [resource])]
        self.engine.downloads[("weather", "")] = SkillDownloadResponse(
            version="v1", content_type="application/zip", data=skill_zip(),
        )
        loader = self.loader(cache_max_age=5)
        first = (await loader.list_skills())[0]
        self.engine.downloads[("weather", "")] = SkillDownloadResponse(
            version="v1",
            content_type="application/zip",
            data=skill_zip(markdown=(
                "---\nname: weather\ndescription: refreshed\n---\nUse weather.txt.\n"
            )),
        )
        with patch("polaris_ai._skill.time.time", return_value=time.time() + 6):
            second = (await loader.list_skills())[0]
        self.assertIsNot(first, second)
        self.assertEqual("refreshed", second.description)
        self.assertEqual(
            2,
            len([m for m, _ in self.engine.skill_calls if m == "download_skill"]),
        )

    async def test_active_skill_keeps_valid_installation_on_corrupt_replacement(self):
        self.engine.downloads[("weather", "")] = SkillDownloadResponse(
            version="v1", content_type="application/zip", data=skill_zip(),
        )
        loader = self.loader(names=["weather"], cache_max_age=5, failure_threshold=0)
        first = (await loader.list_skills())[0]
        with patch("polaris_ai._skill.time.time", return_value=time.time() + 6):
            for data in (b"not a ZIP file", b""):
                self.engine.downloads[("weather", "")] = SkillDownloadResponse(
                    version="v1", content_type="application/zip", data=data,
                )
                self.assertIs(first, (await loader.list_skills())[0])
                self.assertTrue((Path(first.dir) / "SKILL.md").is_file())

    async def test_active_refresh_failure_keeps_the_last_successful_version(self):
        self.engine.downloads[("weather", "")] = SkillDownloadResponse(
            version="v1", content_type="application/zip", data=skill_zip(),
        )
        loader = self.loader(names=["weather"], cache_max_age=5)
        first = (await loader.list_skills())[0]

        self.engine.downloads[("weather", "")] = RuntimeError("download offline")
        with patch("polaris_ai._skill.time.time", return_value=time.time() + 6):
            self.assertIs(first, (await loader.list_skills())[0])

        self.engine.downloads[("weather", "")] = SkillDownloadResponse(
            version="v2", content_type="application/zip", data=b"not a ZIP file",
        )
        with patch("polaris_ai._skill.time.time", return_value=time.time() + 7):
            self.assertIs(first, (await loader.list_skills())[0])

    async def test_fixed_version_failure_does_not_fallback_to_active(self):
        self.engine.downloads[("weather", "")] = SkillDownloadResponse(
            version="v1", content_type="application/zip", data=skill_zip(),
        )
        loader = self.loader(names=["weather"])
        active = (await loader.list_skills())[0]
        self.engine.downloads[("weather", "v2")] = RuntimeError("download offline")

        with self.assertRaisesRegex(RuntimeError, "download offline"):
            await loader.async_get_skill("weather", version="v2")

        self.assertIs(active, loader._cache[("weather", "v1")])

    async def test_online_archive_replaces_recent_offline_active_and_fixed_installations(self):
        for version in ("", "v1"):
            with self.subTest(version=version):
                key = ("weather", version)
                self.engine.downloads[key] = SkillDownloadResponse(
                    version="v1", content_type="application/zip", data=skill_zip(),
                    loaded_from_file=True,
                )
                loader = self.loader(names=["weather"], version=version, cache_max_age=3600)
                offline = (await loader.list_skills())[0]
                self.assertIs(offline, (await loader.list_skills())[0])
                self.engine.downloads[key] = SkillDownloadResponse(
                    version="v1", content_type="application/zip",
                    data=skill_zip(markdown=(
                        "---\nname: weather\ndescription: online\n---\nUse weather.txt.\n"
                    )),
                )
                online = (await loader.list_skills())[0]
                self.assertIsNot(offline, online)
                self.assertEqual("online", online.description)
                self.assertFalse(loader._install_meta[("weather", "v1")].loaded_from_file)

    async def test_damaged_front_matter_triggers_reinstall(self):
        self.download()
        loader = self.loader(names=["weather"], version="v1")
        first = (await loader.list_skills())[0]
        (Path(first.dir) / "SKILL.md").write_text(
            "---\nname: [unclosed\ndescription: broken\n---\nUse weather.txt.\n",
            encoding="utf-8",
        )
        second = (await loader.list_skills())[0]
        self.assertIsNot(first, second)
        self.assertEqual("Weather lookup", second.description)
        self.assertEqual(
            2,
            len([m for m, _ in self.engine.skill_calls if m == "download_skill"]),
        )

    async def test_failure_threshold_zero_aborts_on_first_failure(self):
        self.download("a")
        self.engine.downloads[("b", "v1")] = RuntimeError("offline")
        self.download("c")
        loader = self.loader(names=["a", "b", "c"], version="v1", failure_threshold=0)
        with self.assertRaisesRegex(PolarisSkillLoadError, "threshold"):
            await loader.list_skills()

    async def test_failure_threshold_tolerates_configured_failures(self):
        self.download("a")
        self.engine.downloads[("b", "v1")] = RuntimeError("offline")
        self.download("c")
        tolerant = self.loader(names=["a", "b", "c"], version="v1", failure_threshold=1)
        self.assertEqual(["a", "c"], [skill.name for skill in await tolerant.list_skills()])
        skipping = self.loader(names=["a", "b", "c"], version="v1")
        self.assertEqual(["a", "c"], [skill.name for skill in await skipping.list_skills()])

    async def test_failure_threshold_reports_when_every_skill_fails(self):
        self.engine.downloads[("a", "v1")] = RuntimeError("offline")
        self.engine.downloads[("b", "v1")] = RuntimeError("offline")
        loader = self.loader(names=["a", "b"], version="v1", failure_threshold=5)
        with self.assertRaisesRegex(PolarisSkillLoadError, "every Skill"):
            await loader.list_skills()

    async def test_offline_archive_is_recorded_in_install_metadata(self):
        self.engine.downloads[("weather", "v1")] = SkillDownloadResponse(
            version="v1",
            content_type="application/zip",
            data=skill_zip(),
            loaded_from_file=True,
        )
        loader = self.loader(names=["weather"], version="v1")
        await loader.list_skills()
        self.assertTrue(loader._install_meta[("weather", "v1")].loaded_from_file)

    async def test_not_found_download_uses_dedicated_exception(self):
        self.engine.downloads[("weather", "v1")] = SkillDownloadResponse(
            version="", content_type="application/zip", code=400202, info="not found"
        )
        loader = self.loader(names=["weather"], version="v1")
        with self.assertRaises(PolarisSkillNotFoundError):
            await loader.async_get_skill("weather")
        self.assertFalse(await loader.async_skill_exists("weather"))

    async def test_repository_info_and_source_are_exposed(self):
        published = self.loader()
        self.assertEqual("polaris:default", published.source)
        self.assertEqual(PolarisSkillRepositoryInfo(
            type="polaris", location="namespace:default", writeable=False,
        ), published.get_repository_info())
        self.assertFalse(published.is_writeable())

        mounted = self.loader(service_name="weather-agent")
        self.assertEqual("polaris-mounted:default/weather-agent", mounted.source)
        self.assertEqual(PolarisSkillRepositoryInfo(
            type="polaris-mounted", location="namespace:default/weather-agent",
            writeable=False,
        ), mounted.get_repository_info())

    async def test_nested_archive_and_bom_frontmatter(self):
        self.download(data=skill_zip("weather/", markdown=(
            "\ufeff---\nname: weather\ndescription: Weather lookup\n---\nRead references\n"
        )))
        skill = (await self.loader(names=["weather"], version="v1").list_skills())[0]
        self.assertTrue(Path(skill.dir).name == "weather")
        self.assertTrue((Path(skill.dir) / "weather.txt").is_file())

    async def test_unsafe_archives_are_rejected_and_not_cached(self):
        loader = self.loader(names=["weather"], version="v1")
        for path in ("../escape", "/escape", "C:/escape", "a\\escape"):
            with self.subTest(path=path):
                entry = zipfile.ZipInfo("entry")
                entry.filename = path
                self.download(data=skill_zip(extra=(entry, "unsafe")))
                with self.assertRaisesRegex(ValueError, "Unsafe"):
                    await loader.async_get_skill("weather")
        self.download()
        self.assertEqual("weather", (await loader.list_skills())[0].name)

    async def test_symlink_duplicate_and_archive_bomb_are_rejected(self):
        loader = self.loader(names=["weather"], version="v1")
        stream = io.BytesIO(skill_zip())
        with zipfile.ZipFile(stream, "a") as archive:
            info = zipfile.ZipInfo("link")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "../outside")
        self.download(data=stream.getvalue())
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            await loader.async_get_skill("weather")
        self.download(data=skill_zip(extra=("Weather.txt", "duplicate")))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            await loader.async_get_skill("weather")
        self.download()
        with patch("polaris_ai._skill._MAX_ARCHIVE_BYTES", 10):
            with self.assertRaisesRegex(ValueError, "limit"):
                await loader.async_get_skill("weather")

    async def test_concurrent_loads_download_once(self):
        self.download()
        loader = self.loader(names=["weather"], version="v1")
        results = await asyncio.gather(loader.list_skills(), loader.list_skills())
        self.assertIs(results[0][0], results[1][0])
        self.assertEqual(1, len(self.engine.skill_calls))

    async def test_async_exit_removes_assets_and_preserves_context(self):
        self.download()
        async with self.loader(names=["weather"], version="v1") as loader:
            directory = Path((await loader.list_skills())[0].dir)
        self.assertFalse(directory.exists())
        self.assertFalse(self.context.is_destroy())
        with self.assertRaises(RuntimeError):
            await loader.list_skills()

    async def test_destroyed_context_rejects_cached_content(self):
        self.download()
        loader = self.loader(names=["weather"], version="v1")
        await loader.list_skills()
        self.context.destroy()
        with self.assertRaises(RuntimeError):
            await loader.list_skills()

    async def test_multiple_skill_roots_and_nested_definitions_are_rejected(self):
        loader = self.loader(names=["weather"], version="v1")
        for extra in (("other/asset.txt", "outside"), ("weather/sub/SKILL.md", "nested")):
            with self.subTest(extra=extra):
                self.download(data=skill_zip("weather/", extra=extra))
                with self.assertRaises(ValueError):
                    await loader.async_get_skill("weather")

    async def test_cancelled_extraction_finishes_before_a_retry_reuses_the_skill(self):
        self.download()
        loader = self.loader(names=["weather"], version="v1")
        entered = Event()
        release = Event()
        materialize = loader._materialize

        def blocked_materialize(*args):
            entered.set()
            release.wait(timeout=5)
            return materialize(*args)

        with patch.object(loader, "_materialize", side_effect=blocked_materialize):
            first = asyncio.create_task(loader.list_skills())
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            first.cancel()
            await asyncio.sleep(0)
            retry = asyncio.create_task(loader.list_skills())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await first
            skills = await retry
        self.assertIs(skills[0], (await loader.list_skills())[0])
        self.assertEqual(1, len(self.engine.skill_calls))

    async def test_close_cancellation_while_waiting_for_load_still_cleans_assets(self):
        self.download()
        loader = self.loader(names=["weather"], version="v1")
        directory = Path((await loader.list_skills())[0].dir)
        await loader._lock.acquire()
        closing = asyncio.create_task(loader.async_close())
        await asyncio.sleep(0)
        closing.cancel()
        await asyncio.sleep(0)
        closing.cancel()
        loader._lock.release()
        with self.assertRaises(asyncio.CancelledError):
            await closing
        self.assertFalse(directory.exists())
        self.assertFalse(self.context.is_destroy())
