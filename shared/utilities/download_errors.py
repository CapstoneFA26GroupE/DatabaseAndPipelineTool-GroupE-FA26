"""Safe customer-facing messages; never serialize request headers or signed URLs."""
import httpx


class MissingRouteRecordingsError(ValueError):
    pass


def describe_download_failure(error: Exception) -> dict[str, str]:
    if isinstance(error, MissingRouteRecordingsError):
        return {'code': 'recordings_unavailable', 'message': 'Comma has route metadata but no complete downloadable road-camera, wide-camera and log recordings. Ask your project contact to upload the recordings or provide another route.'}
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status == 401:
            return {'code': 'authentication_failed', 'message': 'Comma rejected your token. Obtain a fresh JWT from jwt.comma.ai, update COMMA_JWT in your account configuration, and restart the application services.'}
        if status == 403:
            return {'code': 'access_denied', 'message': 'Your Comma account does not have access to this route. Ask the device owner to grant access or use an authorized account.'}
        if status == 404:
            return {'code': 'route_not_found', 'message': 'Comma could not find this route. Check the route ID and confirm the recordings are available.'}
        return {'code': 'comma_service_error', 'message': 'Comma could not complete the request. Try again later; if it continues, ask your project contact to check the Comma service.'}
    if isinstance(error, (httpx.RequestError, TimeoutError)):
        return {'code': 'connection_failed', 'message': 'The download timed out or could not connect. Check your internet connection and retry.'}
    if 'replay exited early with code 134' in str(error):
        # S4 Ticket 6: seen with MiLa's night route 2d316dc7e5754b05/00000003--abd4d49a2a.
        # Code 134 = openpilot's replay tool aborted while reading the recording's logs.
        return {'code': 'replay_crashed', 'message': "openpilot's replay tool crashed while reading this recording. This usually means the recording was made with a newer openpilot version than this pipeline supports (v0.9.8). Other routes are not affected. Ask your project contact for a route from a supported device, or report this route ID to the project team."}
    return {'code': 'processing_failed', 'message': 'Replay or frame extraction failed. Check the download-worker logs for details, then retry. Contact your project team if the error continues.'}
