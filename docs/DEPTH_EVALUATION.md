# Depth Anything 3 accuracy evaluation (CS4273_S4_Ticket 2)

How accurate and consistent are the Depth Anything 3 (DA3METRIC-LARGE) depth maps on MiLa footage,
under which conditions do they go wrong, and what should be improved.

**Short answer:** the depth is *smooth and steady* (road flicker under 1%, road surface within 0.2% of
a plane), but its *scale* is off and changes from scene to scene: distances come out about 30–90% too
far depending on where the car is, worst at intersections. The wide camera's depth is not usable as is.
The default depth job also does not produce meters at all (no camera calibration). Seven improvements
are listed at the end; most are candidates for Ticket 10.

## What was tested

| | |
|---|---|
| Route | `d34c14daa88a1e86\|000000ca--7c5d326170` (16 segments, ~15 min, 11,014 frames per camera, daytime, Norman OK) |
| Frames | 60 front-camera frames in 22 clips of 3 consecutive frames, plus 22 wide-camera frames (one per clip) |
| Scenarios | 10, from the pipeline's own labels: lighting (day/night), place (signalized / unsignalized intersection / open road / unknown), motion (stopped / moving) |
| Model | DA3METRIC-LARGE at 504 px (the depth job's default), CPU in Docker on an Apple Silicon Mac |
| Tool | `scripts/evaluate_depth.py` (run with `docker compose --profile tools run --rm depth_eval "<route>"`) |

MiLa footage has no measured depth (no lidar), so the evaluation uses checks that need no ground truth.
They are explained in [Depth-Anything-3.md](../scripts/Depth-Anything-3.md#evaluating-depth-accuracy-cs4273_s4_ticket-2):
the camera height implied by the road depth (scale), how flat the road is, flicker between frames
50 ms apart, front vs wide camera agreement, and usable / sky pixels. Distances in meters use the comma
3/3X focal lengths from openpilot (front 2648 px, wide 567 px) and an assumed camera height of 1.22 m.

## Results

### By place (front camera)

| Place | Frames | Scale error | Road flatness error | Flicker | Front vs wide | Usable pixels | Problem frames |
|---|---|---|---|---|---|---|---|
| Open road | 15 | +49% | 0.4% | 0.8% | 165% | 96% | 0 |
| Signalized intersection | 12 | **+85%** | 0.3% | 1.2% | 94% | 90% | **9** |
| Unsignalized intersection | 12 | +56% | 0.3% | 0.8% | 119% | 92% | **6** |
| Unknown place (parking lot at the start, before GPS) | 21 | +31% | 0.1% | 0.4% | 47% | 98% | 0 |

### By motion and lighting

| Group | Frames | Scale error | Flicker | Problem frames |
|---|---|---|---|---|
| Moving | 27 | +49% | 1.0% | 9 |
| Stopped | 24 | +44% | 0.5% | 6 |
| Unknown speed (start of route) | 9 | +29% | 0.3% | 0 |
| Day | 57 | +45% | 0.7% | 15 |
| Night (3 frames, see finding 6) | 3 | +35% | – | 0 |

### Cameras

| Camera | Frames | Usable pixels | Sky | 95th percentile depth |
|---|---|---|---|---|
| Front | 60 | 95% | 5% | 65 m |
| Wide | 22 | 79% | 21% | **10 m** |

Speed: 3.9 s per frame on CPU (about 12 hours per camera for this one route).

## Findings

**1. Depth is smooth and stable (good).** Road depth changes only 0.7% between frames 50 ms apart
(worst 2.6%), and the road surface is within 0.2% of a flat plane in every scenario. Nothing flickers or
breaks between consecutive frames, stopped or moving. Usable pixels: 95% on the front camera.

**2. Distances come out too far.** On every frame the road depth implies a camera higher than a car's
windshield: median 1.75 m (most frames 1.59–2.30 m). If MiLa's camera is about 1.22 m above the road,
DA3's distances are about **43% too far** (between +27% and +112% per frame). This needs the real mount
height to confirm; on a tall vehicle the bias would be smaller.

![Parking lot at the start of the route: the most consistent frames](depth_evaluation/parking_lot_frame_26.jpg)

**3. The scale changes by scene, worst at intersections.** All 15 problem frames are at intersections.
Signalized intersections come out +85%, unsignalized +56%, open road +49% and the parking lot at the
start +31%. A frame's scale goes together with where the depth puts the horizon (correlation −0.90):
when the scale is high, the ground in the depth map is tilted (horizon about 150 px higher). Two causes
are possible and this evaluation cannot tell them apart: roads that really slope at intersections
(crowned cross-streets), or the model misjudging the ground's tilt in wide-open scenes. Either way,
distances read from these depth maps are least reliable at intersections, which matter most for driving.

![Signalized intersection (Boyd St.): plausible shape, but distances about 90% too far](depth_evaluation/intersection_frame_12957.jpg)

**4. The wide camera's depth is not usable as is.** For the same points, wide-camera depth is 0.54× the
front camera's (0.22–0.71×), its 95th percentile depth is 10 m against 65 m, and 21% of it is marked sky.
The wide camera has a fisheye lens, but DA3 assumes an ordinary lens, and the lower ~40% of every wide
frame is the car's dashboard, which still gets "depth" labels.

![Wide camera: fisheye view with the dashboard filling the lower image](depth_evaluation/wide_camera_frame.jpg)

**5. The default depth job does not output meters.** The job definition the launcher installs
(`launcher/monocular-depth.json`) has no camera calibration, so every exported depth map is in
"focal-normalized" units, not meters. Anyone using the exports as distances is off by a large,
camera-dependent factor.

**6. There is no night footage to compare yet.** The route is daytime. Its 3 "night" frames are frames 2,
7 and 12 of segment 0, the camera's warm-up in the first second (a known day/night tagging issue, fixed
on the Ticket 3 branch). Day vs night depth accuracy needs a night route.

**7. Smaller issues.** The sky mask cuts holes in tree tops and building edges (they get no depth), and a
depth job takes about 12 hours per camera per route on CPU.

## Recommended improvements

| # | Improvement | Fixes | Effort |
|---|---|---|---|
| 1 | Ship comma 3/3X calibration in the default depth job (front 1928×1208, fx = fy = 2648) so exports are in meters | 5 | small |
| 2 | Stop running depth on the wide camera by default, or undistort the fisheye and mask the dashboard first | 4 | small / medium |
| 3 | Optional scale correction: rescale each map so its road plane matches the measured camera height | 2, 3 | medium |
| 4 | Measure MiLa's camera mount height and record it with the vehicle's calibration | 2 | small (lab) |
| 5 | Let depth jobs run on every Nth frame (e.g. 4 per second) and use a GPU when available | 7 | small |
| 6 | Evaluate a night route and a highway route with the same tool | 6 | lab data |
| 7 | Show these evaluation results in the dashboard (depth-quality panel) | usability | medium |

## Limits of this evaluation

- No ground truth: the checks measure consistency and plausibility, not true error against lidar.
- The scale check assumes a flat, visible road in front of the car and a known camera height (1.22 m
  assumed); finding 3 shows slopes and tilt affect it.
- One daytime route, 60 front frames: enough to see clear patterns, not a full statistical study.
- Front vs wide ignores the few centimetres between the lenses and the fisheye distortion near the center.

## Reproduce

```
docker compose --profile tools build depth_eval
docker compose --profile tools run --rm depth_eval "d34c14daa88a1e86|000000ca--7c5d326170"
```

The report is written to `depth_eval_output/<route>_<time>/` (`report.html`, `report.md`, `frames.csv`,
`results.json`). Run it again after any change to compare.
