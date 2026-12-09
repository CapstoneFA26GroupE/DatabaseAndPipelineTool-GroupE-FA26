# Error handling and recovery testing (CS4273_S4_Ticket 6)

How the pipeline behaves when something breaks, what was fixed, and how to re-run the tests.

## Re-run the tests on your computer

With MiLa running and no jobs or downloads active, from the project folder:

```
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Test-Recovery.ps1
```

It stops each service on purpose, checks MiLa's reaction, restarts it, and checks that MiLa
recovers without restarting anything else. Results are printed and saved to `recovery-results.csv`.
Takes 5–10 minutes.

To also test an **interrupted download**, add `-DownloadTest` (needs a failed route on the dashboard;
the script presses Retry on it, restarts the download worker mid-download and checks it resumes):

```
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Test-Recovery.ps1 -DownloadTest
```

## Results on the team PC (12/8, `Test-Recovery.ps1 -DownloadTest`)

| Scenario | While broken | Recovery |
|---|---|---|
| Backend down | no answer; dashboard shows the reconnect banner | answering again 15 s after start |
| Database down | 503 `DATABASE_UNAVAILABLE` | backend answering 19 s after Postgres starts, no restart; **all 6 workers running** |
| CVAT down | health check reports unreachable | CVAT reachable 122 s after start |
| MinIO down | images 503 `STORAGE_UNAVAILABLE`; rest of the API up | images load again 107 s after start |
| Invalid route ID | 400 `INVALID_ROUTE_ID` | nothing to recover |
| Interrupted download (night route `2d316dc7e5754b05/00000003--abd4d49a2a`) | download worker replaced mid-download (18:47) | **resumed by itself** (`Resuming interrupted download`) |
| Interrupted again (download worker restarted, 18:55) | second interruption | stopped as designed: `Interrupted download failed after automatic resume`, clear message, no endless loop |

The 12/8 run first found a new problem: stopping Postgres **crashed the download worker and it
never came back** (no restart policy), leaving routes stuck in "download queue". Fixed with
`restart: unless-stopped`; the re-run shows all workers back after the outage.

Earlier run (11/28) found two other problems, both fixed: a stopped Postgres gave a 500 (Docker
removes its hostname, so the error said "failed to resolve host"), and a stopped MinIO gave a 500
for images.

## All failures checked

| Failure | Before | After | How it was tested |
|---|---|---|---|
| **Backend stops** | Dashboard showed errors; users had to reload. | Dashboard shows *Reconnecting automatically* and refreshes itself when the backend is back (about 3 s after start). | Real backend stopped/started; browser test (S2 Ticket 8). |
| **Backend frozen** (running but not answering) | Dashboard waited forever. | Requests give up after 20 s and the dashboard reconnects. | Browser test with a backend that never answers. |
| **Database connection drops silently** (e.g. laptop sleeps) | **Backend froze until restarted by hand.** Requests on the dead connection waited forever. Seen for real on 11/26. | Request fails after ~70 s with `DATABASE_UNAVAILABLE`; the next request works immediately once the network is back, **no restart**. | Network to a real Postgres cut mid-session (firewall rule). With the old settings the request was still hanging after 5 minutes. |
| **Database stops** | Generic 500 `INTERNAL_ERROR`. | 503 `DATABASE_UNAVAILABLE` with a fix hint; dashboard reconnects; backend works again as soon as Postgres is back, no restart. | Real Postgres stopped/started; `Test-Recovery.ps1` scenario 2 on the team PC. |
| **CVAT stops responding** | User had to notice and press *Refresh CVAT*. | Top-bar indicator notices within 15 s and restarts CVAT after ~45 s (never during jobs). | Browser test (S2 Ticket 8); `Test-Recovery.ps1` scenario 3. |
| **CVAT unreachable after sleep** (traefik proxy stuck) | Startup waited 5 minutes, then failed. Seen for real on 11/26. | Startup restarts traefik automatically after 60 s and carries on. | Startup script logic tested in PowerShell with simulated Docker. |
| **Backend frozen at startup** | Startup waited 5 minutes, then failed. | Startup restarts the backend once after 60 s. | Same. |
| **`localhost` broken after sleep** (`127.0.0.1` still works) | Dashboard said "Could not reach the backend" with no explanation. Seen for real on 11/26. | Startup detects it and prints the fix (quit Docker Desktop, `wsl --shutdown`, reopen). Restarting containers doesn't help, so it doesn't try. | Same. |
| **Invalid route ID** imported | 500 `INTERNAL_ERROR` crash. | 400 `INVALID_ROUTE_ID` with an example of a correct ID. | Real backend. |
| **Recording openpilot can't replay** (MiLa night route) | "Replay or frame extraction failed. Check the logs." | Explains openpilot's replay crashed, most likely a newer openpilot recording, and that retrying won't help. | Unit test with the real error text from 11/4. |
| **Restarting CVAT froze the backend** | Every other request waited while the CVAT container restarted. | Restart runs in the background; other requests keep working. | Unit test. |
| **MinIO (image storage) stops** | Images gave a generic 500 `INTERNAL_ERROR`, and each image request blocked the backend while it waited for MinIO. | Images return 503 `STORAGE_UNAVAILABLE` with a fix hint; the rest of MiLa keeps working; images load again once MinIO is back (85 s on the team PC, mostly MinIO starting up). | `Test-Recovery.ps1` scenario 4 on the team PC. |
| **Segment download fails** | Already handled (S2 Ticket 10): each segment is retried automatically with growing waits. | Replay crashes (exit 134) are no longer retried, since they fail the same way every time; this saves several minutes per segment. | Code reviewed; replay-crash message unit-tested. |
| **Workers crash when the database restarts** | Found by `Test-Recovery.ps1` on the team PC (12/8): stopping Postgres crashed the download worker ("the database system is shutting down"), and **it never came back**. Only Postgres and MinIO had a restart policy, so new routes sat in "download queue" forever. | Backend, frontend and all workers have `restart: unless-stopped`, so a crashed worker comes back by itself, and on startup it resumes interrupted work (below). Scenario 2 now also checks every worker is running again. | `Test-Recovery.ps1` scenario 2 (checks all 6 workers). |
| **Every successful segment downloaded 3 times** | A bug in the retry loop: after a successful download it never stopped, so each segment was extracted again until all 3 attempts were used. Imports took about 3x as long. | Stops after the first successful attempt; a failed attempt is still retried. | Unit tests (`test_open_pilot_download_worker.py`): success = 1 attempt, fail-then-success = 2. |
| **Download worker restarts mid-download** (interrupted download) | Route marked failed; it had to be deleted and imported again. Segments still downloading stayed stuck if the route had already started uploading. | **Resumes by itself** once: finished segments and their files are kept, the half-written segment is downloaded again. A second interruption fails only the unfinished segments with a clear message; finished ones still upload. | Real Postgres + worker code (resume, finish, second interruption); `Test-Recovery.ps1 -DownloadTest` scenario 6. |
| **Upload worker restarts mid-upload** | Segment marked failed ("delete the route and import it again"). | Back in the upload queue if its files are still there; frames already uploaded are skipped. Fails with a clear message if interrupted twice or the files are gone. | Real Postgres + worker code. |
| **Missing input data** (downloaded files deleted before upload) | Raw file-path error, or, if only the images were gone, the segment was marked **uploaded with 0 images**. | Checked before uploading: the segment fails with `SEGMENT_DATA_MISSING`, saying exactly what is missing (folder, images, or `logs.json`). | Real Postgres + worker code; unit tests. |
| **Failed route** | Only fix was to delete it and import it again. | **Retry** button on the route card and route page (`POST /routes/{id}/retry`): clears the old data and runs it again. Only failed routes can be retried (409 `ROUTE_NOT_FAILED` otherwise). | Real Postgres + backend (retry, 409, 404). |

## What changed

- `shared/db/url.py`: database connections now use a 10 s connect timeout and TCP keepalives
  (dead connections are detected within about a minute instead of never).
- `backend/main.py` + `shared/utilities/database_errors.py`: database connection errors (recognised by
  their SQLSTATE: none, `08xxx` or `57P0x`) return 503 `DATABASE_UNAVAILABLE` instead of 500.
- `shared/services/thumbnail_service.py`: images are read from MinIO in a background thread, and a
  stopped MinIO returns 503 `STORAGE_UNAVAILABLE` instead of 500.
- `shared/services/route_service.py`: invalid route IDs raise the existing `InvalidRouteIdError` (400).
- `scripts/Start-MiLa.ps1`: waits can repair once: restart traefik if CVAT isn't reachable after
  60 s; restart the backend if it isn't answering after 60 s; explain broken `localhost`.
- `shared/utilities/download_errors.py`: clear message for openpilot replay crashes.
- `open_pilot_download_worker/src/main.py`: replay crashes are not retried.
- `docs/ERROR_GUIDE.md`: documents `DATABASE_UNAVAILABLE`, `STORAGE_UNAVAILABLE`, `BACKEND_TIMEOUT` and the replay crash.
- `docker-compose.yaml`: `restart: unless-stopped` for the backend, frontend and all workers.
- `scripts/Test-Recovery.ps1`: repeatable recovery test (`-DownloadTest` adds the interrupted-download scenario); scenario 2 checks that every worker is running again.
- `open_pilot_download_worker/src/main.py`: stop retrying after a successful download (was 3x);
  resume interrupted downloads once, keeping finished segments.
- `open_pilot_upload_worker/src/main.py`: resume interrupted uploads (skipping frames already
  uploaded) and check input files before uploading.
- `shared/utilities/recovery.py`: the resume limit and the missing-files check.
- `backend/api/routers/routes.py` + `frontend/src/components/RetryRouteButton.tsx`: Retry for failed routes.
- Tests: `tests/unit/test_recovery.py`, `tests/unit/test_open_pilot_download_worker.py`.

## Known limitations

- A database that is **running but frozen** (not crashed, not disconnected) can still hold a
  request until the dashboard's 20 s timeout; the backend itself only gives up when the connection
  is dropped.
- Recordings openpilot v0.9.8 can't replay (like the night route) still can't be processed;
  the message now says so clearly. Supporting newer recordings would mean upgrading openpilot in
  `open_pilot_download_worker`.
- Interrupted work is resumed automatically only **once**. If the route itself makes the worker
  crash, resuming forever would loop, so a second interruption fails it and the user presses Retry.
- Retry starts the route over from the beginning (it does not keep segments that already uploaded).
- The CVAT health check runs inside Docker, so it can't see the traefik problem; the startup script
  handles that one instead.
