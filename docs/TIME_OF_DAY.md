# Day / night tagging (CS4273_S3_Ticket 2)

Every image is tagged **daytime** or **night_time**, and each segment and route gets a
majority label (**daytime**, **night_time** or **mixed**). The dashboard can filter by it.

## How it works

- **Score:** **median** brightness (0–255) of the top 40% of the image, which is mostly sky.
- **Rule:** score below `TIME_OF_DAY_SKY_THRESHOLD` (default **35**) → `night_time`, otherwise `daytime`.
- **Segments and routes:** majority vote of their front camera images. If the smaller group is
  at least 20% of the images, the label is `mixed`.
- **Camera warm-up:** the first second of a recording (segment 0, frames below 20) is too dark
  while the camera adjusts. Those frames are left out of the vote and take the segment's label.

(Changed in S4 Ticket 3, see [Validation](#validation-s4-ticket-3) below: it used the average and
a threshold of 40 before.)
- Images that can't be read are stored as `unknown` and skipped in the vote.

## Where it runs

- **New routes:** `open_pilot_upload_worker` tags each image while uploading it. No extra steps.
- **Routes uploaded before this feature:** when the upload worker has nothing to upload, it tags
  one older segment at a time by reading its images back from MinIO. Existing routes get tagged
  automatically a few minutes after startup.

## Where to see it

- **Dashboard → Routes:** badge on each route card and an **All Times of Day** filter.
- **Route page:** badge on each segment card and the same filter for segments.
- **API:** `GET /time-of-day/frames?time_of_day=night_time&camera=front_regular` lists matching images.
  Routes and segments include `time_of_day` (and routes `time_of_day_counts`).
- **Database:** `frames.time_of_day` and `frames.brightness` (migration `e5a7c19d3b42`).

## First results (S3 Ticket 2, old method: average, threshold 40)

Measured on our two daytime routes (28 segments, 1,786 front camera images):

| | Value |
|---|---|
| Median sky score | 88 |
| Lowest 1% of sky scores | 52.6 |
| Images tagged daytime | 1,782 of 1,786 (99.8%) |
| Segments tagged daytime | 28 of 28 (100%) |

The 4 images below 40 were all camera warm-up frames from the first second of a recording,
before the camera exposure settled. The segment vote still labels those segments daytime.

## Validation (S4 Ticket 3)

### What was tested
- **Real images:** 865 front-camera images from all 16 segments of route
  `d34c14daa88a1e86|000000ca--7c5d326170`, recorded in daylight on an overcast day. Every image is
  daytime (checked by eye, including the darkest ones).
- **Simulated low light:** every 5th image (173) darkened to 50% and 35% brightness (dusk), 15% and
  8% (night), and 10% with four bright streetlight-like spots added in the upper part of the picture
  (night with streetlights). Simulated images are only a stand-in: a real camera adjusts its exposure
  in the dark, so real night images will look different.

### Results

| Condition (truth) | Old: average, threshold 40 | New: median, threshold 35 |
|---|---|---|
| Real daytime (865) | 99.5% | 99.5% before warm-up rule, **100%** with it |
| Night, 15% and 8% brightness (night) | 100% | 100% |
| Night with streetlights (night) | **4%** | **100%** |
| Dusk, 50% brightness (ambiguous) | 64% called daytime | 31% called daytime |
| Dusk, 35% brightness (ambiguous) | 8% called daytime | 3% called daytime |

### Mistakes found and fixed
1. **Night with streetlights looked like daytime.** A few bright lights in the sky pull the
   *average* up past the threshold. The *median* ignores small bright spots. Fixed by switching to
   the median.
2. **Camera warm-up frames were tagged night.** The only real-image mistakes (4 of 865) were frames 2,
   7, 13 and 14 of segment 0: the first second of the recording, before the exposure settles. They
   are 4 in a row, so smoothing over neighbouring frames did not fix them. Fixed with the warm-up
   rule above.
3. **Overcast days were close to the threshold.** The darkest normal daytime image scores 41 with
   the median, just above 40. Moved the threshold to 35 for more room; every simulated night image
   still scores below 35 (highest: 33).

Existing tags are cleared by migration `f2b8d4e6a1c3` and re-tagged automatically by
`open_pilot_upload_worker` when it is idle (a few minutes for two routes).

### Checking new MiLa footage
`scripts/evaluate_time_of_day.py` measures accuracy on any route, using your own labels:

```
python scripts/evaluate_time_of_day.py sheet "<route id>" --sample 100
```
Open the HTML file it writes, mark each image Day or Night, and click **Download labels**. Then:
```
python scripts/evaluate_time_of_day.py score time_of_day_labels.csv
```
It prints accuracy, a day/night confusion table, every mistake with its score, and the threshold
that would have worked best on your labels. It uses `GET /time-of-day/frames/{frame_pk}/image` to
show each image.

## Known issues

- **Not yet tested on real night-time data.** The MiLa night route
  (`2d316dc7e5754b05/00000003--abd4d49a2a`) fails to extract (openpilot's replay crashes on it).
  Once real night routes are available, label them with `scripts/evaluate_time_of_day.py` and adjust
  `TIME_OF_DAY_SKY_THRESHOLD` for `open_pilot_upload_worker` if the suggested threshold differs.
- **Dusk and dawn** are genuinely in between and may be labelled either way. The simulation can't
  predict this well because it ignores the camera's automatic exposure.
- **Very dark overcast or rainy days** could score below 35. Not seen in our data; worth checking on
  new routes.
- Tunnels and parking garages will be tagged night while inside them.
