"""Check how accurate the day/night tags are (CS4273_S4_Ticket 3).

Step 1 - make a labeling page for a route (needs MiLa running):
    python scripts/evaluate_time_of_day.py sheet "d34c14daa88a1e86|000000ca--7c5d326170" --sample 100

    Open the HTML file it writes, mark each picture Day or Night by what you see
    (dusk counts as night if headlights would be needed), then click
    "Download labels". Do this for several routes, ideally day and night ones.

Step 2 - score the tags against your labels:
    python scripts/evaluate_time_of_day.py score time_of_day_labels.csv [more.csv ...]

    Prints accuracy, a confusion table, every mistake (with its brightness
    score), and the threshold that would have worked best on your labels. To try
    a new threshold, set TIME_OF_DAY_SKY_THRESHOLD for open_pilot_upload_worker.

Uses only the Python standard library.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import random
import sys
import urllib.parse
import urllib.request
from collections import Counter

LABELS = ("daytime", "night_time")


def fetch_frames(api: str, route_id: str) -> list[dict]:
    query = urllib.parse.urlencode({"route_id": route_id, "camera": "front_regular", "limit": 5000})
    with urllib.request.urlopen(f"{api}/time-of-day/frames?{query}", timeout=30) as response:
        return json.load(response)


def spread_sample(frames: list[dict], size: int, seed: int) -> list[dict]:
    """Pick frames spread over the whole route, plus every frame the tagger called night."""
    frames = sorted(frames, key=lambda f: (f["segment_id"], f["frame_id"]))
    if len(frames) <= size:
        return frames
    step = len(frames) / size
    picked = {int(i * step) for i in range(size)}
    rng = random.Random(seed)
    night = [i for i, f in enumerate(frames) if f["time_of_day"] == "night_time"]
    picked.update(rng.sample(night, min(len(night), size // 4)))
    return [frames[i] for i in sorted(picked)]


def make_sheet(args: argparse.Namespace) -> None:
    frames = fetch_frames(args.api, args.route_id)
    if not frames:
        sys.exit(f"No tagged frames for {args.route_id}. Is MiLa running and the route uploaded and tagged?")
    sample = spread_sample(frames, args.sample, args.seed)
    out = args.out or "time_of_day_labeling.html"
    cards = "\n".join(
        f'<figure data-pk="{f["frame_pk"]}" data-route="{html.escape(f["route_id"])}" '
        f'data-seg="{f["segment_id"]}" data-frame="{f["frame_id"]}">'
        f'<img loading="lazy" src="{args.api}/time-of-day/frames/{f["frame_pk"]}/image" alt="">'
        f'<figcaption>seg {f["segment_id"]} · frame {f["frame_id"]}'
        f'<span><label><input type="radio" name="l{f["frame_pk"]}" value="daytime"> Day</label>'
        f'<label><input type="radio" name="l{f["frame_pk"]}" value="night_time"> Night</label>'
        f'<label><input type="radio" name="l{f["frame_pk"]}" value="skip"> Unsure</label></span>'
        f"</figcaption></figure>"
        for f in sample
    )
    page = f"""<!doctype html><html><head><meta charset="utf-8"><title>Day/night labeling</title>
<style>
body{{font-family:system-ui,sans-serif;margin:16px;background:#faf6ef;color:#1a1a1a}}
header{{position:sticky;top:0;background:#faf6ef;padding:8px 0;border-bottom:1px solid #ccc;display:flex;gap:12px;align-items:center;flex-wrap:wrap}}
main{{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:12px;margin-top:12px}}
figure{{margin:0;background:#fff;border:1px solid #ddd}} img{{width:100%;display:block;aspect-ratio:1928/1208;background:#eee}}
figcaption{{padding:6px 8px;font-size:13px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px}}
figure.done{{outline:2px solid #1f8a4c}} button{{padding:6px 14px;font-size:14px}}
</style></head><body>
<header><strong>Day/night labeling</strong><span>{html.escape(args.route_id)} · {len(sample)} images</span>
<span id="count">0 labelled</span><span>Label by what you see. Dusk counts as night if headlights would be needed.</span>
<button id="dl">Download labels</button></header>
<main>{cards}</main>
<script>
const figs=[...document.querySelectorAll('figure')];
document.addEventListener('change',e=>{{e.target.closest('figure').classList.add('done');
document.getElementById('count').textContent=figs.filter(f=>f.querySelector('input:checked')).length+' labelled';}});
document.getElementById('dl').onclick=()=>{{
 const rows=[['frame_pk','route_id','segment_id','frame_id','label']];
 for(const f of figs){{const c=f.querySelector('input:checked'); if(c&&c.value!=='skip') rows.push([f.dataset.pk,f.dataset.route,f.dataset.seg,f.dataset.frame,c.value]);}}
 const csv=rows.map(r=>r.map(v=>'"'+String(v).replace(/"/g,'""')+'"').join(',')).join('\\n');
 const a=document.createElement('a'); a.href=URL.createObjectURL(new Blob([csv],{{type:'text/csv'}}));
 a.download='time_of_day_labels.csv'; a.click();}};
</script></body></html>"""
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(page)
    print(f"Wrote {out} with {len(sample)} images. Open it in a browser while MiLa is running.")


def score(args: argparse.Namespace) -> None:
    truth: dict[int, str] = {}
    routes: set[str] = set()
    for path in args.labels:
        with open(path, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if row["label"] in LABELS:
                    truth[int(row["frame_pk"])] = row["label"]
                    routes.add(row["route_id"])
    if not truth:
        sys.exit("No Day/Night labels found in the CSV file(s).")
    frames = {f["frame_pk"]: f for r in routes for f in fetch_frames(args.api, r)}
    pairs = [(truth[pk], frames[pk]) for pk in truth if pk in frames]
    missing = len(truth) - len(pairs)

    confusion = Counter((t, f["time_of_day"]) for t, f in pairs)
    correct = sum(n for (t, p), n in confusion.items() if t == p)
    print(f"Labelled images scored: {len(pairs)}" + (f" ({missing} not found in MiLa)" if missing else ""))
    print(f"Accuracy: {correct}/{len(pairs)} = {correct / len(pairs):.1%}\n")
    print(f"{'you said':>12} | {'tag daytime':>11} | {'tag night':>9} | {'other':>5}")
    for t in LABELS:
        other = sum(n for (tt, p), n in confusion.items() if tt == t and p not in LABELS)
        print(f"{t:>12} | {confusion[(t, 'daytime')]:>11} | {confusion[(t, 'night_time')]:>9} | {other:>5}")

    wrong = sorted((f["segment_id"], f["frame_id"], t, f["time_of_day"], f["brightness"]) for t, f in pairs if t != f["time_of_day"])
    print(f"\nMistakes ({len(wrong)}):")
    for seg, frame, t, p, b in wrong[:50]:
        print(f"  seg {seg:>2} frame {frame:>5}: you said {t}, tagged {p} (sky score {b})")

    scored = [(t, f["brightness"]) for t, f in pairs if f["brightness"] is not None]
    if {t for t, _ in scored} == set(LABELS):
        best = max(range(5, 120), key=lambda th: sum((b < th) == (t == "night_time") for t, b in scored))
        hits = sum((b < best) == (t == "night_time") for t, b in scored)
        print(f"\nBest threshold on these labels: {best} ({hits}/{len(scored)} = {hits / len(scored):.1%}). Current default: 35.")
    else:
        print("\nLabel both day and night images to get a threshold suggestion.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default="http://localhost:8000", help="MiLa backend address")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("sheet", help="make a labeling page for a route")
    p.add_argument("route_id")
    p.add_argument("--sample", type=int, default=100)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--out")
    p.set_defaults(func=make_sheet)
    p = sub.add_parser("score", help="score tags against labels from the labeling page")
    p.add_argument("labels", nargs="+")
    p.set_defaults(func=score)
    args = parser.parse_args()
    args.api = args.api.rstrip("/")
    args.func(args)


if __name__ == "__main__":
    main()
