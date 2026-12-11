import ast, asyncio, logging, tempfile, unittest, sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'shared'))
from utilities.annotation_retry import is_transient_annotation_error, RETRY_DELAYS

class HttpFailure(Exception):
    def __init__(self,status): self.status=status

class RetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.record=NS(status='queued',artifact_id=None,error=None)
        self.segment=NS()
        self.session=NS(commit=AsyncMock(),rollback=AsyncMock(),expire_all=Mock())
        async def status(**kw):
            self.record.status=kw['status']
            if 'error' in kw: self.record.error=kw['error']
        self.runs=NS(get_job_segment_run=AsyncMock(return_value=self.record),set_status=AsyncMock(side_effect=status))
        async def download(**kw):
            kw['dest_path'].mkdir(); (kw['dest_path']/'frame.png').write_text('test')
        self.download=NS(download_segment_frames=AsyncMock(side_effect=download))
        self.cvat=NS(get_detections_for_segment=Mock(return_value=Path(self.temp.name)/'labels.json'))
        self.artifacts=NS(create_artifact=AsyncMock(return_value=NS(artifact_id='new-artifact')))
        self.sleep=AsyncMock()
        import shutil, uuid
        self.env=dict(asyncio=NS(sleep=self.sleep),logger=logging.getLogger('test'),DATA_DIR=Path(self.temp.name),
            uuid4=uuid.uuid4,shutil=shutil,RETRY_DELAYS=RETRY_DELAYS,is_transient_annotation_error=is_transient_annotation_error,
            _job_run_label=lambda *args:'test job',safe_job_error=lambda e:type(e).__name__,
            JobSegmentRunStatus=NS(RUNNING='running',SUCCEEDED='succeeded',FAILED='failed',CANCELLED='cancelled'),
            JobType=NS(DEPTH='depth'),ArtifactKind=NS(JSON='json',ZIP='zip'),
            JobSegmentRunNotFoundError=RuntimeError,SegmentNotFoundError=RuntimeError,
            build_cvat_detection_from_key=Mock(return_value=object()))
        tree=ast.parse((ROOT/'cvat_worker/main.py').read_text(encoding='utf-8-sig'))
        node=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='process_job_segment_run')
        import __future__
        exec(compile(ast.Module(body=[node],type_ignores=[]),'worker-under-test','exec',flags=__future__.annotations.compiler_flag),self.env)
        self.kw=dict(job_run_num=6,job_def_id=1,route_id='test',camera='front_regular',segment_id=0,
            implementation_key='test',config={},job_type='object_detection',job_segment_run_service=self.runs,
            segment_artifact_download_service=self.download,segment_service=NS(get_segment=AsyncMock(return_value=self.segment)),
            artifact_service=self.artifacts,cvat_service=self.cvat,
            minio_service=NS(bucket_name='test',put_job_segment_run_data=Mock(return_value=NS(object_name='test.json'))),session=self.session)

    async def run_segment(self):
        return await self.env['process_job_segment_run'](**self.kw)

    async def test_transient_error_recovers_without_rewriting_completed_segments(self):
        self.cvat.get_detections_for_segment.side_effect=[HttpFailure(500),Path('labels.json')]
        self.assertIsNone(await self.run_segment())
        self.assertEqual(self.record.status,'succeeded')
        self.assertIsNone(self.record.error)
        self.sleep.assert_awaited_once_with(5)
        self.artifacts.create_artifact.assert_awaited_once()
        self.assertTrue(all(c.kwargs['segment_id']==0 for c in self.runs.set_status.await_args_list))
        self.assertEqual(list(Path(self.temp.name).iterdir()),[])

    async def test_completed_annotations_are_never_reprocessed(self):
        self.record.status='succeeded'; self.record.artifact_id='preserved'
        self.assertIsNone(await self.run_segment())
        self.download.download_segment_frames.assert_not_awaited()
        self.runs.set_status.assert_not_awaited()
        self.assertEqual(self.record.artifact_id,'preserved')

    async def test_permanent_failure_is_not_retried(self):
        self.cvat.get_detections_for_segment.side_effect=HttpFailure(403)
        await self.run_segment()
        self.assertEqual(self.record.status,'failed')
        self.assertEqual(self.cvat.get_detections_for_segment.call_count,1)
        self.sleep.assert_not_awaited()

    async def test_exhaustion_is_bounded_and_reports_failure(self):
        self.cvat.get_detections_for_segment.side_effect=HttpFailure(503)
        error=await self.run_segment()
        self.assertIn('exhausted after 3 attempts',error)
        self.assertEqual(self.cvat.get_detections_for_segment.call_count,3)
        self.assertEqual([c.args[0] for c in self.sleep.await_args_list],[5,15])
        self.artifacts.create_artifact.assert_not_awaited()
        self.assertEqual(self.record.status,'failed')

    async def test_ambiguous_database_write_is_not_replayed(self):
        self.artifacts.create_artifact.side_effect=TimeoutError()
        await self.run_segment()
        self.sleep.assert_not_awaited()
        self.assertEqual(self.cvat.get_detections_for_segment.call_count,1)

    async def test_cancel_during_backoff_stops_retry(self):
        self.cvat.get_detections_for_segment.side_effect=TimeoutError()
        async def cancel(_delay): self.record.status='cancelled'
        self.sleep.side_effect=cancel
        await self.run_segment()
        self.assertEqual(self.cvat.get_detections_for_segment.call_count,1)
        self.assertEqual(self.record.status,'cancelled')

    def test_retry_policy(self):
        import errno
        for status in [408,429,500,502,503,504]: self.assertTrue(is_transient_annotation_error(HttpFailure(status)))
        for status in [400,401,403,404,409,422]: self.assertFalse(is_transient_annotation_error(HttpFailure(status)))
        for error in [ValueError(),FileNotFoundError(),OSError(errno.ENOSPC,'full')]: self.assertFalse(is_transient_annotation_error(error))
        self.assertTrue(is_transient_annotation_error(ConnectionResetError()))
        self.assertTrue(is_transient_annotation_error(TimeoutError()))

if __name__=='__main__': unittest.main()
