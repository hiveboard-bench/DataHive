# DataHive

`datahive-tools`: the client-side package a lab installs to collect,
validate, annotate, and upload HiveBoard manipulation episodes to its
private Hugging Face dataset repo.

> **Credits & Attribution**: All pipeline architecture, workflows, and core design in DataHive are directly adapted from and credited to [**Oopsie Data**](https://github.com/oopsie-data) (`oopsie-data` / `oopsie_data_tools`). Everything in DataHive — from the CLI workflow, robot profiles, and dataset indexing to the annotation GUI and Hugging Face Hub synchronization pipeline — was built upon the pipeline and concepts developed by the Oopsie Data team.

## Install

```
pip install datahive-tools
pip install "datahive-tools[video]"       # optional: OpenCV, so videos are actually checked
pip install "datahive-tools[converter]"   # optional: convert LeRobot v3 datasets
```

Requires Python 3.10 or newer. This installs the `datahive` command.

## Quickstart

```
datahive init                 # one-time: writes ~/.datahive/config.yaml (0600)
datahive new-profile          # writes samples/robot_profile.yaml -- fill in ONCE
# ... record episodes into samples/{session}/episodes/{episode}.h5 + .mp4 ...
datahive check <episode_id>   # pre-annotation health check (frames, Hz, MP4s)
datahive annotate <episode_id>
datahive bulk-annotate --session <session_id> ...   # many episodes at once
datahive validate <episode_id>
datahive upload <episode_id>
datahive sync                 # reconcile all of samples/ with the Hub
datahive list
datahive delete <episode_id>
datahive interface --port 8000 # local web GUI, localhost only (alias: serve)
```

## The sections of `datahive interface`

Opening the interface shows a start screen with two sections, plus an About and FAQ area. Both sections share the same `samples/` tree.

- **Runner** – runs HiveBoard trials. Create a session (operator and date; the lab ID comes from `datahive init` and the platform ID from the robot profile), generate the trial plan (5 trials for each chosen task, shuffled or ordered), then run each trial in one of two modes, switchable at any time:
  - **Manual**: 5 s countdown, stopwatch, sounds and automatic timeout in the browser (Space starts and stops), then record the outcome and **upload the HDF5 file and one video per camera in the robot profile**. The trial counts as valid only when all of them are uploaded and the episode passes validation.
  - **Automatic**: send the trial to your robot script (below). It records the episode, and you annotate it in the Annotate section, which opens on that episode. Tick **Annotate later** to record trials one after another without annotating each. The Runner moves straight to the next trial, and Review offers **Annotate N pending** to annotate the batch at once.
- **Annotate** – review recorded episodes, annotate them, validate the data, and upload it to the Hub.

Robot side of automatic mode:

```python
from datahive.collect import CollectClient

robot = CollectClient("samples", base_url="http://127.0.0.1:8000")
while True:
    task = robot.wait_for_task()             # blocks until you press "Send to robot"
    with robot.new_writer(task) as writer:   # EpisodeWriter for that trial
        ...                                  # append_proprioception / append_command / attach_video
    robot.finish(writer)                     # hands the episode over, waits for the annotation
```

Trials are saved as rows of `samples/<session_id>/trials_<session_id>.csv`; all times are stored in UTC.

### Reviewing drawer and shock absorber trials

Follow the [HiveBoard stage guide](https://github.com/hiveboard-bench/HiveBoard/blob/main/Documentation/HOW_TO_FILL_TRIALS.md#quick-reference-for-stage-numbering).
Start with the drawer completely removed and insert it into the fixed housing. For the shock
absorber, move the loose part onto the fixed pin. Record the last completed stage, including
on failures. Use 0 for no grasp, 1 for grasp, 2 for alignment (including partial insertion)
and 3 for full insertion.

Saved stage numbers alone cannot tell you which sequence a lab used. Check the recording,
notes and any local `samples/attachments.yaml` overrides. The earlier DataHive drawer guide
used 1 for grasping the handle, 2 for opening and 3 for closing. Keep the original numbers
and identify confirmed open-and-close trials in `notes` when reporting results. The earlier
shock absorber guide treated the pin as the moving part. Verify which part actually moved
before comparing trials.

## Annotating many episodes at once

Record a batch first, then annotate it in one step. Episodes that already have an annotation are
skipped unless you pass `--overwrite`. Each episode keeps the task it was recorded for and the
operator of its Runner session, and its completion time comes from its own recording.

- **GUI**: tick the episodes in the Annotate list (or a whole day), then press **Annotate** in the
  selection bar. The values you enter go to every selected episode.
- **CLI, same values for all**:
  `datahive bulk-annotate --session S --outcome success --strategy prehensile --annotator-name ANN`
  (or list episode ids, or use `--all`).
- **CLI, per-episode values**: `datahive bulk-annotate --session S --template labels.csv` writes one row
  per unannotated episode. Fill in the outcomes and failure causes, then run
  `datahive bulk-annotate --sheet labels.csv`. Flags given with `--sheet` fill the blank cells.

Each episode is validated after it is annotated. A bad episode is reported and does not stop the batch.

## Optional force–torque data

Record a six-axis end-effector wrench with robot states, actions and camera recordings to
study mechanism resistance and variation between printed parts. DataHive supports wrist
force–torque sensors and wrench estimates from joint torques, with explicit source, frame,
moment-origin and sign metadata. Per-episode measurement context identifies specimens,
friction rings and experimental conditions.

See [Force–torque recording and part variability](docs/force-torque.md) for the recording
API, a suggested measurement protocol and the limits of cross-laboratory comparisons.
Trials with altered initial states or motion targets must be labelled as protocol variants.

## Example: a full robot integration

[**fr3_datahive**](https://github.com/hiveboard-bench/fr3_datahive) collects DataHive episodes
with a Franka Research 3: a ready-to-run Docker container (ROS 1 Noetic, libfranka, franka_ros,
joystick teleop) that implements the robot side of both Manual and Automatic collection above.
Use it as a reference for wiring up `CollectClient` / `EpisodeWriter` against a real robot loop.

## Converting an existing dataset

`datahive convert` (from `datahive-tools[converter]`) converts LeRobot Dataset v3.x
recordings into the DataHive episode layout. It writes through `EpisodeWriter` and
`annotate_episode`, so the output passes `datahive check` / `validate` unchanged.

```
datahive convert-profile samples --profile so101
datahive convert-probe --source owner/dataset
datahive convert-annotations-template --source owner/dataset --output labels.csv
datahive convert samples --source owner/dataset \
  --lab-id mylab --operator-name OPERATOR_NAME --annotator-name ANNOTATOR_NAME \
  --attachment-id valve_ball --strategy prehensile --annotations labels.csv
```

Without labels, `--assume-success` records an explicit assumption (not a real label);
fill in a sidecar CSV and re-run for real annotations. Source data below 100 Hz is
linearly resampled to the target rate and marked `provenance: estimated`. The bundled
SO-101 profile declares degree-valued arm joints and converts them to radians.

## AI assistant skills

Two skills for AI coding assistants (e.g. Claude Code) live in `src/datahive/skills/`:

- `datahive-data-prep` – how to lay out, format, annotate and check data under `samples/` so it validates.
- `datahive-auto-collect` – how automatic collection works and how to adapt the robot script to your setup.

Install them for Claude Code with:

```
datahive install-skill          # into ./.claude/skills (this project)
datahive install-skill --user   # into ~/.claude/skills (all projects)
datahive install-skill --dir DIR --force
```

## Development

```
git clone https://github.com/hiveboard-bench/DataHive
cd DataHive
pip install -e ".[dev]"
pytest
datahive convert-selftest
```

All tests run with no real network access and no real Hugging Face
credentials. The `dev` extra includes the converter dependencies.

## Credits & Acknowledgments

All credit for the underlying pipeline architecture goes to the **Oopsie Data** (`oopsie-data` / `oopsie_data_tools`) project. DataHive was built on top of their pipeline patterns, including:

- **Interactive Annotation & GUI**: The web-based annotator interface, video playback controls, task picker, episode navigation, and failure classification.
- **Data Lifecycle**: The full `init` -> `new-profile` -> `annotate` -> `validate` -> `upload` -> `sync` pipeline.
- **Dataset Structure & Profiling**: Hardware platform specification snapshots, HDF5 episode storage, and Hub reconciliation.

We are deeply grateful to the Oopsie Data contributors for their pioneering work in robotic data pipelines.
