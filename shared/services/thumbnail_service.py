import asyncio

from urllib3.exceptions import HTTPError as StorageConnectionError

from services.frame_service import FrameService
from repositories.segment_repository import SegmentRepository
from services.minio_service import MinioService
from services.errors import StorageUnavailableError, SegmentNotFoundError, FrameNotFoundError, FrameArtifactNotFoundError, ArtifactNotFoundError
from db.enums import ArtifactRole, CameraType
from services.frame_artifact_service import FrameArtifactService
from services.artifact_service import ArtifactService

class ThumbnailService:
    def __init__(
        self,
        segment_repository: SegmentRepository,
        minio_service: MinioService,
        frame_service: FrameService,
        frame_artifact_service: FrameArtifactService,
        artifact_service: ArtifactService
    ) -> None:
        self._segment_repository = segment_repository
        self._minio_service = minio_service
        self._frame_service = frame_service
        self._frame_artifact_service = frame_artifact_service
        self._artifact_service = artifact_service

    async def get_segment_thumbnail_stream(self, route_id: str, segment_id: int):
        segment = await self._segment_repository.get_by_id(route_id, segment_id)
        if segment is None:
            raise SegmentNotFoundError(route_id, segment_id)

        frames = await self._frame_service.get_frames_by_route_segment(
            route_id=route_id,
            segment_id=segment_id,
            camera=CameraType.FRONT_REGULAR
        )
        if not frames:
            raise FrameNotFoundError(frame_pk=0)

        middle_frame = frames[len(frames) // 2]

        frame_artifact = await self._frame_artifact_service.get_frame_artifact(
            frame_pk=middle_frame.frame_pk,
            role=ArtifactRole.FRAME_IMAGE
        )
        if frame_artifact is None:
            raise FrameArtifactNotFoundError(
                frame_pk=middle_frame.frame_pk,
                role=ArtifactRole.FRAME_IMAGE
            )

        artifact = await self._artifact_service.get_artifact(frame_artifact.artifact_id)
        if artifact is None:
            raise ArtifactNotFoundError(artifact_id=frame_artifact.artifact_id)

        return await self._open_object(artifact.bucket, artifact.object_key)

    async def get_frame_image_stream(self, frame_pk: int):
        """Stream one frame's image, e.g. for the day/night labeling page (S4 Ticket 3)."""
        frame_artifact = await self._frame_artifact_service.get_frame_artifact(
            frame_pk=frame_pk,
            role=ArtifactRole.FRAME_IMAGE
        )
        if frame_artifact is None:
            raise FrameArtifactNotFoundError(frame_pk=frame_pk, role=ArtifactRole.FRAME_IMAGE)
        artifact = await self._artifact_service.get_artifact(frame_artifact.artifact_id)
        if artifact is None:
            raise ArtifactNotFoundError(artifact_id=frame_artifact.artifact_id)
        return await self._open_object(artifact.bucket, artifact.object_key)

    async def _open_object(self, bucket: str, object_key: str):
        """Open an image in MinIO. Runs in a thread so a slow or stopped MinIO can't freeze the backend,
        and reports "storage unavailable" (503) instead of a generic 500 (S4 Ticket 6)."""
        try:
            return await asyncio.to_thread(
                self._minio_service.minio_client.get_object,
                bucket_name=bucket,
                object_name=object_key,
            )
        except (StorageConnectionError, OSError) as exc:
            raise StorageUnavailableError() from exc
