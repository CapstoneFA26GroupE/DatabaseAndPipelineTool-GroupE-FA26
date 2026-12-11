"""No database or object-store writes: exercise the real service with mocked dependencies."""
import asyncio
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from db.enums import JobSegmentRunImportStatus
from services.delete_service import DeleteService


class DeleteResponsivenessTests(unittest.IsolatedAsyncioTestCase):
    def service(self, delete_objects=Mock(), delete_task=Mock()):
        artifacts = [SimpleNamespace(object_key="example", bucket="test")]
        session = SimpleNamespace(scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: artifacts)))
        return DeleteService(
            segment_repository=Mock(),
            minio_service=SimpleNamespace(delete_objects=delete_objects),
            route_repository=SimpleNamespace(get_by_id=AsyncMock(return_value=None)),
            artifact_repository=SimpleNamespace(delete=AsyncMock()),
            cvat_service=SimpleNamespace(delete_task=delete_task),
            job_segment_run_import_service=SimpleNamespace(get_by_route_id=AsyncMock(return_value=[])),
            job_run_service=SimpleNamespace(list_job_runs_by_route=AsyncMock(return_value=[])),
            job_definition_service=Mock(), session=session,
        )

    async def assert_responsive(self, action):
        ticks = []
        async def heartbeat():
            for _ in range(5):
                await asyncio.sleep(0.01)
                ticks.append(time.monotonic())
        task = asyncio.create_task(heartbeat())
        await action
        count_during_delete = len(ticks)
        await task
        self.assertGreater(count_during_delete, 0, "Storage I/O blocked the API event loop")

    async def test_minio_delete_does_not_block_other_requests(self):
        threads = []
        def slow_delete(**kwargs):
            threads.append(threading.get_ident())
            time.sleep(0.15)
        await self.assert_responsive(self.service(delete_objects=slow_delete).delete_route("test"))
        self.assertNotEqual(threads[0], threading.get_ident())

    async def test_cvat_delete_does_not_block_other_requests(self):
        item = SimpleNamespace(status=JobSegmentRunImportStatus.LOADED, task_id=123)
        await self.assert_responsive(self.service(delete_task=lambda **kw: time.sleep(0.15)).delete_job_segment_run_import_artifacts(item))

    async def test_storage_failures_still_propagate_before_database_deletion(self):
        service = self.service(delete_objects=Mock(side_effect=RuntimeError("storage unavailable")))
        with self.assertRaisesRegex(RuntimeError, "storage unavailable"):
            await service.delete_route("test")
        service._route_repository.get_by_id.assert_not_awaited()
        service._artifact_repository.delete.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
