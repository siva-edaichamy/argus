# Setting up Argus in a lab

This guide gets the full demo running in a lab. You get seven looped cameras, zones, alarms with triage, the Activity view, Ask and How it works. Everything runs on your own machines. Once the one-time downloads are done, nothing at runtime reaches the internet.

The script `scripts/lab_setup.py` sets up and runs Argus itself. Each step can be re-run safely and skips what is already in place. The inference server (Triton for detection, plus an optional language model) is a dependency that you run your own way. [Inference server](#inference-server) says exactly what Argus expects of it.

```bash
python scripts/lab_setup.py all     # one-time setup: asks a few questions, then builds everything
python scripts/lab_setup.py start   # runs Argus; open http://127.0.0.1:8095
```

## What you need

| Piece | Needed for | Notes |
|---|---|---|
| **An inference server: NVIDIA Triton serving RF-DETR** | person detection | Yours to run; see [Inference server](#inference-server). Our dev machine runs all seven cameras on one RTX 5070 Ti; `eval/load/RESULTS.md` has the sizing. Detection on CPU is too slow (about 1.6 cameras). |
| **Greenplum 7** | the record, Activity, Ask | Your own cluster. You need a superuser login once, to create the database and roles. |
| **RabbitMQ 3.13 or later** | events between the apps | Use your own broker, or let the script run one in Docker. Stream queues are built in, so no plugin is needed. |
| **An OpenAI-compatible language model** (optional) | Ask, the shift briefing, alarm triage | For example, Ollama serving `gemma4:26b`. Without one, alarms still work, but those three features are off. |
| Python 3.11+ and [uv](https://docs.astral.sh/uv/) | the apps | `pip install uv` works. |
| Internet, during setup only | MEVA footage, Python packages, the RabbitMQ image if used | Nothing is fetched once Argus runs. |

**Licences you are accepting by setting this up.** These are all listed in `docs/provenance.md`:

- MEVA footage is CC-BY-4.0. Attribute it to Kitware Inc. and IARPA; the console does this in its footer.
- RF-DETR is Apache-2.0.
- Gemma has its own terms of use.
- The NVIDIA Triton container is covered by NVIDIA's container licence.

## Step by step

`all` runs the steps below in this order. If one fails, fix the cause, then re-run `all`, or just that step, for example `python scripts/lab_setup.py db`.

1. **`env`: the site's settings.**
   - It asks for:
     - the Greenplum host;
     - passwords for the two roles it will create (`tw_owner` owns the tables, and `tw_app` is the apps' login);
     - a RabbitMQ URI, or Enter for a local broker;
     - your Triton's gRPC address, and whether it also serves the optional following model;
     - an optional language-model URL;
     - the site time zone.
   - It writes `.env`, which git ignores. Passwords are not echoed, and they never go anywhere else.
   - If `.env` already exists, it is left alone; edit it by hand. `.env.example` explains every variable.
2. **`rabbit`: a local broker.** This runs only when `.env` points RabbitMQ at this machine.
   - It starts `rabbitmq:4.2-management` in Docker as `ag-rabbit`, on 127.0.0.1 only.
   - The management page is http://127.0.0.1:15672.
3. **`venvs`: the Python environments** for ag-vision and ag-console, from the lockfiles. They go under `ARGUS_HOME`:
   - `%LOCALAPPDATA%\argus` on Windows;
   - `~/.cache/argus` elsewhere.
4. **`footage`: the camera loops.**
   - It downloads 10 minutes of seven MEVA cameras from MEVA's public bucket.
   - It turns them into looping MP4s under `ARGUS_HOME/footage/loops`.
5. **`db`: the database.**
   - `db/bootstrap.py` connects once as a Greenplum superuser:
     - set `GP_ADMIN_USER` if the superuser is not `gpadmin`;
     - you are prompted for its password, which is not stored.
   - It creates the `terriwatch` database, the two roles and the three schemas. It never drops anything, and it leaves an existing role or database as it is.
   - `db/apply.py` then creates the Argus tables and views as `tw_owner`.
6. **`check`: what is still missing.**
   - It lists every piece as `ok`, `optional` or `MISSING`, and checks that Greenplum, RabbitMQ, Triton and the language model answer.
   - Run it any time.

## Running it

```bash
python scripts/lab_setup.py start                  # this machine only
python scripts/lab_setup.py start --host 0.0.0.0   # let other lab machines open the console
```

This starts three processes and stops them all on Ctrl+C:

- **ag-vision** (port 8090) reads the cameras and finds people.
- the **devsink** writes events into Greenplum.
- **ag-console** (port 8095) is the console.

Logs go to `ARGUS_HOME/logs`. Start your inference server first.

`--host 0.0.0.0` has no login. Use it only on a closed lab network.

### What you should see

1. **Live.** Seven cameras play, and the patrol rotates the large view every 12 s.
2. **Alarms.** Within a minute or two, people walk into the zones. A camera lights red, and an alarm card appears.
   - With a language model, triage sorts each alarm into Needs review or Routine about 10 s later.
3. **Acknowledge and clear** an alarm. Each step lands in the audit trail.
4. **Activity** shows the last hour per camera and the triage decisions.
5. **Ask:** type a question in the header bar, for example "What happened at the loading dock in the last hour?"
6. **How it works** shows the architecture with live numbers.

## Inference server

Argus calls two kinds of model server. Run them however suits the lab: on the same GPU machine, on a shared GPU host, or on a platform such as VCF Private AI Foundation.

### Detection: NVIDIA Triton (required)

ag-vision calls Triton over **gRPC** at `TRITON_URL` (`host:port`, no scheme, usually port 8001). The model must be named **`rfdetr`** and keep this interface:

| | Name | Type | Shape | Meaning |
|---|---|---|---|---|
| input | `frame` | UINT8 | `[1, H, W, 3]` | one RGB frame. ag-vision sends 576×576. |
| output | `dets` | FP32 | `[1, 300, 4]` | boxes as centre-x, centre-y, width, height, as fractions of the frame |
| output | `labels` | FP32 | `[1, 300, 91]` | COCO class logits. Argus keeps class 1, person. |

The repo builds this model and holds its Triton config:

- **The model.** Export RF-DETR Medium (Apache-2.0), then fold the resize and normalisation into the graph, so clients can send raw frames:
  ```bash
  uv run --no-project --with "rfdetr[onnx]" python inference/tools/export_rfdetr.py --size medium --out <dir>
  uv run --no-project --with onnx python inference/tools/add_preprocess.py <dir>/model.onnx <repo>/rfdetr/1/model.onnx
  ```
  Each tool writes a `.sha256` beside the file it makes. Check it on the inference host.
- **The config** is `inference/triton/rfdetr/config.pbtxt`. It runs two copies on the GPU with TensorRT FP16, and caches the engines in `/models/rfdetr/trt_cache`, so change that path if your model repository lives elsewhere. The first load builds the engines and takes minutes.
- **One way to run it** is `deploy/local/run_triton.sh`. It is our dev setup: Docker plus the NVIDIA Container Toolkit, which `deploy/local/setup_wsl_gpu_docker.sh` installs on Ubuntu or WSL. Set `AG_MODELS_DIR` to the folder that holds `rfdetr/model.onnx`. It binds Triton to 127.0.0.1 only.

To check it, run `curl -X POST <triton-host>:8000/v2/repository/index`. `rfdetr` should be `READY`.

### Following people between cameras: `osnet_ain` on the same Triton (optional)

This is used only for cam6 → cam7 and only when `AG_REID=on`. Its interface:

- input `crops`: UINT8 `[n, 256, 128, 3]`, person crops;
- output `fingerprint`: FP32 `[n, 512]`, unit length.

Its config is `inference/triton/osnet_ain/config.pbtxt`. The model is built from the torchreid model zoo's OSNet-AIN x1.0 (MSMT17) weights by `inference/tools/add_reid_preprocess.py`. **Those weights are trained on a research-only dataset** and are flagged for legal review in `docs/provenance.md`, so get your own review first. Without this model, leave `AG_REID=off` and everything else works.

### Language model (optional)

This is used for Ask, the shift briefing and alarm triage. It is never on the alarm path.

- Any **OpenAI-compatible `/chat/completions`** endpoint will do, set in `AG_LLM_BASE_URL` (ending in `/v1`) and `AG_LLM_MODEL`.
- It must accept **tool calls** (for Ask) and **images** (for triage's vision check).
- We use Gemma 4 26B through Ollama (`ollama pull gemma4:26b`). Gemma has its own terms of use.
- Argus's rules allow only models of US, UK or EU origin, never PRC origin. Hold a substitute to the same rule.

## Alarm clips in Hadoop (optional)

Cameras stream all the time, and Argus records nothing by default. ag-vision keeps only the last minute of each camera in memory. When an alarm needs review, the console keeps a clip of it in your Hadoop (HDFS) data lake, from 5 s before the alarm to 15 s after. The clip is the camera's own video, with no re-encoding, and it plays from the alarm's detail view. Routine alarms keep no clip.

Greenplum is the only part that talks to Hadoop, through PXF, as in the `fusion_int` project. So the apps need no Hadoop client and no route to the cluster. You need:

1. **PXF on your Greenplum, with a server definition for your Hadoop cluster.** `fusion_int/deploy/pxf/README.md` walks through it: NameNode address, Kerberos, replication. Argus uses the server named `hdfs` unless you set `AG_PXF_SERVER`.
2. **PXF enabled in the `terriwatch` database.** `db/bootstrap.py` does this when PXF is installed. By hand, as a superuser in `terriwatch`:
   ```sql
   CREATE EXTENSION IF NOT EXISTS pxf;
   GRANT SELECT, INSERT ON PROTOCOL pxf TO tw_owner;
   ```
3. **An HDFS directory owned by the user PXF writes as.** That is `pxf.service.user.name` in the server's `pxf-site.xml`. As an HDFS superuser:
   ```bash
   hdfs dfs -mkdir -p /argus-lake/clips
   hdfs dfs -chown -R <pxf user>:<group> /argus-lake
   ```
   For a different path, set `AG_CLIP_ROOT` in `.env`, without the leading slash.
4. **Rerun `python scripts/lab_setup.py db`, then restart.** This creates `ag_bronze.clip_out`, which writes clips, and `ag_bronze.clip`, which reads them back. How it works then counts alarm clips on the Tanzu Data Lake box.

Without PXF, the clip tables are skipped and everything else works.

Plan for these:

- **Size.** A clip is the camera's own bitrate times about 20 s, plus up to one keyframe interval. That is about 5 MB for the SD loops and 15 MB for the 720p ones. Use cameras' sub-streams where you can.
- **Bandwidth.** Each clip travels from the console host to Greenplum once, then from Greenplum to HDFS. On a site network this takes a second. Over a slow VPN it can take a minute, but uploads queue and never hold up alarms.
- **Retention.** PXF writes files but cannot delete them, so retention is an HDFS job for your admin. Every clip is a separate Parquet file, so compact them at scale.
- **Policy.** These are video recordings of people. Agree how long they are kept and who may see them before turning this on outside a lab.

## Optional pieces

- **Following people between cameras (cam6 → cam7).** Serve `osnet_ain` (see above), set `AG_REID=on` in `.env`, and restart.
- **Your own camera.** Uncomment `cam8` in `vision/cameras.yaml`. Put its RTSP URL, password included, in `.env` as `CAM8_RTSP_URL`, never in the YAML.
  - Draw its zones in the Zones tab.
  - Park a PTZ camera on one preset, because zones are in picture coordinates.
  - To rehearse without a camera, `deploy/local/rtsp_publish.py` turns a video file into an RTSP stream.
- **Settings.** `.env.example` documents the settings you may want to change:
  - frame rate (`AG_FPS`);
  - the CPU motion prefilter (`AG_PREFILTER`);
  - dwell time (`AG_DWELL_S`);
  - the briefing interval (`AG_BRIEF_EVERY_S`).

## When something is wrong

| Symptom | Cause and fix |
|---|---|
| Cameras play, but nothing is ever detected | Triton is not answering on `TRITON_URL`, or `rfdetr` is not `READY`. Run `check`, then list the models (see above). On its first load it may still be building engines. |
| Triton in WSL (our dev setup): detection stops after a while | WSL stops its VM when no session is open. Keep `wsl -d Ubuntu -- sleep infinity` running. If port 8001 goes stale after a container restart, run `wsl --shutdown` and start again. |
| Clips are not stored ("not stored" on How it works) | Check the console log for the PXF error. `Permission denied ... inode="/..."` means the HDFS directory is missing or not owned by the PXF user (step 3 above). |
| `db` fails with a permission error | The bootstrap needs a superuser. Set `GP_ADMIN_USER`, and make sure `pg_hba.conf` lets this machine in for `tw_owner`, `tw_app` and the superuser. |
| Activity is empty | The devsink isn't writing. Check `ARGUS_HOME/logs/devsink.log`, and check that RabbitMQ and Greenplum show as `ok` in `check`. |
| Ask, the briefing and triage say they are off | No language model is set, or it doesn't answer. Set `AG_LLM_BASE_URL` and `AG_LLM_MODEL` in `.env`, and restart. |
| The console looks out of date after an update | Do a hard refresh of the browser tab. |

## Resetting

- Stop with Ctrl+C.
- The recorded history is in Greenplum's `ag_bronze`, `ag_silver` and `ag_gold` schemas in `terriwatch`. The script never deletes it. Clearing it is your call, made by hand.
- Footage, venvs and logs are all under `ARGUS_HOME`. Deleting that folder removes them, and the next `all` rebuilds them.
