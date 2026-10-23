# Following a person across cameras (M4): footage research

Researched 2026-10-23. The question: can MEVA show a real camera-to-camera walk-through that we can demo and measure?

## Sources

- **MEVA KF1 site map**: `s3://mevadata-public-01/phase2-known-facility-site-map.pdf`, v1.3. It shows camera positions and which areas each camera sees.
- **MEVID** (Davila et al., WACV 2023, Kitware): person IDs on MEVA, 158 identities, 598 outfits, 8,092 tracklets, 33 cameras. The participants were consenting actors.
  - Annotations: `s3://mevadata-public-01/mevid-annotations/mevid-v1-annotation-data.zip` (12 MB).
  - Clip list: `github.com/Kitware/MEVID/mevid-v1-video-URLS.txt` (976 five-minute clips).
  - **Licence for the MEVID annotations: not stated.** The repo has no LICENSE file. MEVA itself is CC-BY-4.0. Confirm with Kitware before shipping anything derived from MEVID; using it for internal evaluation is lower risk.
  - Not used: `mevid-v1-actor-checkin-photos.zip`. These are photos of the actors, which Argus has no use for (no identification).

## What we found

1. **Our five cameras are poor for handoff.** They come from four MEVA areas.
   - **cam1 (G336) and cam2 (G436) overlap**: both see roads 1–3 from opposite ends, and MEVID shares 60 person-outfits between them. A person appears on both *at the same time*, far away and small. That is multi-view, not a handoff.
   - cam3 (G301), cam4 (G300) and cam5 (G476) share almost nobody with each other or with cam1 and cam2.
   - G476 (thermal) is not in MEVID at all.
2. **The best pair is G341 (bus lot) → G506 (bus station exterior).** It has the most shared identities in MEVID (125 person-outfits).
   - The views touch at one point: the parked cars on G341's right edge are the cars at G506's top right.
   - **G341 is the colour twin of our cam5 (G476 thermal)**: same mount, same view.
   - Both are 1920×1080 at 30 fps.
3. **MEVID annotated both cameras in our exact window**: 2018-03-07 17:00 and 17:05, plus 43 other five-minute windows. So the actors in that ten minutes carry MEVID identities.
4. **Our own pipeline on that pair** (RF-DETR plus our tracker, 5 fps, 17:00–17:10):
   - 173 tracks on G341 and 207 on G506 in ten minutes. The scene is busy, and distant people break into several tracks.
   - Gaps from a track ending on one camera to a track starting on the other are **flat** across −60 s to +120 s. Restricting to the shared edge leaves them flat too: G506's top-right corner looks across a busy lot (136 track starts in ten minutes).
   - **Timing and position alone cannot link people here. An appearance model (OSNet) is required.**
   - Ranking candidates by clothing colour turns up plausible crossings within seconds: a red jacket over dark trousers, and a group pulling suitcases. These are not verified: the crops were 30–90 px tall, and colour also matches many people in dark clothes.

## What this means for M4

- **Re-ID crops must be cut from the full-resolution frame**, not the 1024-px frame used for detection. At 1024 px, a person 40 m away is too small to describe.
- **Ground truth for accuracy:** MEVID's labelled chips (`mevid-v1-bbox-test.tgz`, 13 GB) can measure OSNet rank-1 accuracy on MEVA-like footage. The annotation zip has no timestamps, so a scripted walk-through for the demo still needs a crossing found and checked by hand on G341 → G506.
- **Topology and transit time** stay in the design (adjacent cameras, believable walking time). They cut candidates down, but here they are not enough on their own.

## Options for the demo cameras (user decision)

- **A.** Add G341 and G506 as two extra cameras just for the handoff scene. Keep the five as they are; cam6 stays for the real RTSP camera. (Renamed 2026-10-23: the pair is now cam6/cam7, and the RTSP slot is cam8.)
- **B.** Replace cam5's thermal G476 with its colour twin G341, and add G506. This loses the night/IR scene.
- **C.** Use cam1 → cam2 (G336 → G436) as "seen by two cameras at once". Weaker: overlapping views, small far-off people.
