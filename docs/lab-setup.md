# Setting up Argus in a lab

This guide gets the full demo running in a lab. You get seven looped cameras, zones, alarms with triage, the Activity view, Ask and How it works. Everything runs on your own machines. Once the one-time downloads are done, nothing at runtime reaches the internet.

The script `scripts/lab_setup.py` does the work. Each step can be re-run safely and skips what is already in place.

```bash
python scripts/lab_setup.py all     # one-time setup: asks a few questions, then builds everything
python scripts/lab_setup.py start   # runs Argus; open http://127.0.0.1:8095
```

## What you need

| Piece | Needed for | Notes |
|---|---|---|
| **A machine with an NVIDIA GPU** | person detection (Triton) | Linux with Docker, or Windows 11 with WSL Ubuntu. Our dev machine runs all seven cameras on one RTX 5070 Ti; `eval/load/RESULTS.md` has the sizing. Detection on CPU is too slow (about 1.6 cameras). |
| **Greenplum 7** | the record, Activity, Ask | Your own cluster. You need a superuser login once, to create the database and roles. |
| **RabbitMQ 3.13 or later** | events between the apps | Use your own broker, or let the script run one in Docker. Stream queues are built in, so no plugin is needed. |
| **An OpenAI-compatible language model** (optional) | Ask, the shift briefing, alarm triage | For example, Ollama serving `gemma4:26b`. Without one, alarms still work, but those three features are off. |
| Python 3.11+ and [uv](https://docs.astral.sh/uv/) | the apps | `pip install uv` works. |
| Internet, during setup only | MEVA footage, the RF-DETR weights, Python packages, container images | Nothing is fetched once Argus runs. |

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
     - the Triton address (Enter for this machine);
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
5. **`models`: RF-DETR Medium for Triton.**
   - It exports the model to ONNX and folds the image preprocessing into it, with a SHA-256 checksum.
   - The result is `ARGUS_HOME/models/rfdetr/model.onnx`.
6. **`triton`: NVIDIA Triton on the GPU.**
   - It runs `deploy/local/run_triton.sh`, which starts the `ag-triton` container (WSL Ubuntu on Windows).
   - It waits until the detector is ready. **The first start builds TensorRT engines and takes several minutes.** Later starts are quick.
   - If Triton runs on another host, copy `ARGUS_HOME/models` there and run `run_triton.sh` on it.
   - The script assumes Docker and the NVIDIA Container Toolkit are already installed. On Ubuntu or WSL, `deploy/local/setup_wsl_gpu_docker.sh` installs both (it uses sudo).
7. **`db`: the database.**
   - `db/bootstrap.py` connects once as a Greenplum superuser:
     - set `GP_ADMIN_USER` if the superuser is not `gpadmin`;
     - you are prompted for its password, which is not stored.
   - It creates the `terriwatch` database, the two roles and the three schemas. It never drops anything, and it leaves an existing role or database as it is.
   - `db/apply.py` then creates the Argus tables and views as `tw_owner`.
8. **`check`: what is still missing.**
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

Logs go to `ARGUS_HOME/logs`. On Windows, `start` also keeps the WSL VM awake, because Triton stops when it sleeps.

`--host 0.0.0.0` has no login. Use it only on a closed lab network.

### What you should see

1. **Live.** Seven cameras play, and the patrol rotates the large view every 12 s.
2. **Alarms.** Within a minute or two, people walk into the zones. A camera lights red, and an alarm card appears.
   - With a language model, triage sorts each alarm into Needs review or Routine about 10 s later.
3. **Acknowledge and clear** an alarm. Each step lands in the audit trail.
4. **Activity** shows the last hour per camera and the triage decisions.
5. **Ask:** type a question in the header bar, for example "What happened at the loading dock in the last hour?"
6. **How it works** shows the architecture with live numbers.

## Optional pieces

- **Following people between cameras (cam6 → cam7).** This needs the OSNet-AIN model at `ARGUS_HOME/models/osnet_ain/model.onnx`. It is built from the torchreid model zoo weights by `inference/tools/add_reid_preprocess.py`.
  - The weights are trained on MSMT17, a research-only dataset, and are flagged for legal review in `docs/provenance.md`. Get your own review before using them.
  - Without the model, `.env` has `AG_REID=off` and everything else works. Once it is in place:
    1. set `AG_REID=on`;
    2. rerun the `triton` step;
    3. restart.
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
| Cameras play, but nothing is ever detected | Triton is not answering. Run `check`, then `docker logs ag-triton`. On the first start it may still be building engines. |
| Windows: detection stops after a while, or right after Triton was restarted | WSL went to sleep, or its port forwarding went stale. Run `wsl --shutdown`, then `start` again. Docker and `ag-triton` come back by themselves. |
| Triton is up but detection never answers | List what loaded with `curl -X POST localhost:8000/v2/repository/index`. A missing re-ID model is expected to show as unavailable, and detection keeps working. |
| `db` fails with a permission error | The bootstrap needs a superuser. Set `GP_ADMIN_USER`, and make sure `pg_hba.conf` lets this machine in for `tw_owner`, `tw_app` and the superuser. |
| Activity is empty | The devsink isn't writing. Check `ARGUS_HOME/logs/devsink.log`, and check that RabbitMQ and Greenplum show as `ok` in `check`. |
| Ask, the briefing and triage say they are off | No language model is set, or it doesn't answer. Set `AG_LLM_BASE_URL` and `AG_LLM_MODEL` in `.env`, and restart. |
| The console looks out of date after an update | Do a hard refresh of the browser tab. |

## Resetting

- Stop with Ctrl+C.
- The recorded history is in Greenplum's `ag_bronze`, `ag_silver` and `ag_gold` schemas in `terriwatch`. The script never deletes it. Clearing it is your call, made by hand.
- Footage, models, venvs and logs are all under `ARGUS_HOME`. Deleting that folder removes them, and the next `all` rebuilds them.
