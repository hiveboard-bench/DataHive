# Layout and format

Everything below is enforced by `datahive check` / `datahive validate` (source of truth:
`check.py`, `consistency.py`, `validate.py`). Schema id: `datahive_episode_v1`.

## Directory layout (inside `samples/`)

```
samples/
  robot_profile.yaml
  <session_id>/
    trials_<session_id>.csv
    episodes/
      <episode_id>.h5
      <episode_id>_cam_<camera_name>.mp4
```

- `session_id`: letters, digits, `_` and `-` only. Runner default:
  `<lab_id>_<platform_id>_<YYYYMMDD>` (a `_2`, `_3` suffix if that exists). Use one session per
  testing day, or per batch.
- `episode_id`: unique across all of `samples/`. Runner uses `<session_id>_t<trial_id>`
  (e.g. `mylab_franka_x_20260919_t7`). `trial_id` is the position in the trial plan
  (`"1"`..`"65"`); it links the `.h5` header to its row in `trials_<session_id>.csv`.
- Videos: the file name must be exactly `<episode_id>_cam_<camera_name>.mp4`, where
  `<camera_name>` is a camera `name` from `robot_profile.yaml` (case and spelling identical),
  and the header's `cameras[].file` must hold that file name (relative, no directories).
- HuggingFace rejects more than **10,000 files in one directory**. `episodes/` holds one `.h5`
  plus one `.mp4` per camera per episode, so start a new session well before that (a warning
  appears at 90%). A 65-trial run is nowhere near it.

## How many trials, and what each one is

- A full benchmark evaluation has 5 trials on each of the 13 tasks = 65 trials. Runner shuffles them by default so conditions
  interleave. One episode = one trial = one attempt at one task.
- Record the whole attempt from before motion starts until success, failure or timeout. Each
  standard task has a timeout (see `annotation.md`); an episode must last **1 s to 600 s**.
- Characterization studies and dataset contributions may contain other numbers of episodes.
  Label altered protocols `other`. Annotate their documented target, without applying the
  standard task's stages or timeout. Do not include them in standard benchmark comparisons.

## The `.h5` file

Root attributes (the header) + two groups. Use `EpisodeWriter` to produce all of it.

### Header (root attrs)

Dict/list values are stored as JSON strings, and the attr `_json_fields` lists which keys are
JSON. Native scalars otherwise. Required for validation:

- `lab_id` (not empty, not `your_lab_id`), `platform_id`, `session_id`, `episode_id`, `trial_id`
- `task_ids`: `[attachment_id]`, e.g. `["valve_ball"]`
- `schema_version`: `datahive_episode_v1` (`_v0` still reads, with a warning)
- `created_at`: UTC timestamp
- `low_level.mode` (`stock`|`custom`) and a non-empty `cameras` list
- the rest is a snapshot of `robot_profile.yaml` (see `robot-profile.md`), plus
  `collection_mode` (`manual` | `automatic` | none) and `policy`
- `task_variant`: `standard` (the attachment's own start state and success criterion) or
  `other` (the trial deviates from it, for example a part started already engaged or a partial
  turn); `other` requires `task_variant_notes` describing the initial state, target, success
  criterion and timeout. Older episodes have none, read as
  **unspecified**. Verify their protocol before using them as standard benchmark results. Set it with `EpisodeWriter(..., task_variant="other", task_variant_notes="...")`.

- `measurement_context`: optional JSON object for per-episode specimen IDs, condition, ring
  dimensions, tare information and motion intervals. Keys are experiment-defined. Preserve it
  during conversion. Join `task_variant` and this context to trial rows before comparisons.

### `/observations/robot_states` — robot state, at least 100 Hz

| dataset | shape per step | notes |
|---|---|---|
| `timestamp` | scalar | **required**; monotonic seconds (`units_and_frames.timestamp`) |
| `joint_position` | `(n_joints,)` | `n_joints` must equal `len(manipulator.joint_names)` |
| `joint_velocity` | `(n_joints,)` | optional |
| `joint_torque_or_current` | `(n_joints,)` | optional |
| `ee_pose` | e.g. `(7,)` | position (m) + orientation in `robot_state_orientation_representation` |
| `ee_state` | e.g. `(1,)` | gripper opening/state |
| `ee_wrench` | `(6,)` | optional; `[fx, fy, fz, tx, ty, tz]` in N and N·m, sensor/estimator output with declared filtering. Requires `force_torque_sensor` (type, axes, moment origin, sign) |

Each dataset carries a `provenance` attr: `measured` (default) or `estimated` (interpolated,
filtered, or computed). For `ee_wrench`, explicitly use `measured` for `wrist_ft` and
`estimated` for `joint_torque_estimate`. Declare native and additional filtering separately
in the sensor metadata. Supply one finite six-vector on every state row or omit the stream
for the whole episode. Do not fill missing wrench readings with zero.

### `/actions` — what was sent to the robot

- `timestamp` (scalar) and one dataset per action field in `action_space`, such as
  `joint_position`, `cartesian_velocity`, or `gripper_position`.
- `EpisodeWriter.append_command(target=...)` accepts a flat vector in `action_space` order and
  splits it into named datasets. It also accepts a mapping from action names to values.
- `control_mode` is stored once in the episode header because a recording uses one mode.
- Joint datasets have one value per arm joint; gripper datasets use `end_effector.actuated_dof`.
- `joint_binary` stores one 0/1 value per arm joint; `gripper_binary` stores one 0/1 open/close value.
- `cartesian_position` stores XYZ followed by its orientation representation;
  `cartesian_velocity` stores linear XYZ and angular XYZ.
- A single base action uses the remaining vector values as its width; when passing a mapping,
  its width can be any positive size because mobile base conventions differ.

### Consistency rules across the file

- **Every dataset in `/observations/robot_states` and `/actions` must have the same number of
  steps.** Log robot states and actions on the same tick.
- Values numeric and finite (no NaN/inf). No empty datasets.
- Timestamps strictly increasing; median sample rate **>= 100 Hz** (99 Hz tolerated); no gap
  larger than 3x the median interval. `control_freq` in the profile should match the real rate
  within 10% (else a warning).
- At least 2 steps; duration 1-600 s.

## Videos (`.mp4`, one per profile camera)

The video files remain beside the `.h5` file. Their filenames are also listed in
`/observations/video_paths/<camera_name>` and in the root `cameras` header attribute.

- Side length between **180 and 1280 px** (each side); e.g. 640x480 or 1280x720.
- **All cameras identical** in resolution, fps and frame count (frame counts within 1).
- Video duration (`frames / fps`) within **0.5 s** of the episode duration; fps within 0.5 of
  what the header records; header resolution matches the real one.
- Non-empty, decodable. H.264 is recommended so the browser GUI can play it (not enforced).
- Video content is only inspected when OpenCV is installed: `pip install 'datahive-tools[video]'`.
  Without it you get a warning, not a pass — install it.
- `EpisodeWriter.attach_video(camera, src)` copies/moves the file into place and fills the
  header's `file`, `resolution`, `fps`, `encoding` from the actual video.

## Converting existing data

LeRobot Dataset **v3.x** can be converted in one step with `datahive convert` (install
`datahive-tools[converter]`):

```bash
datahive convert-probe --source <path-or-repo>          # what the adapter sees
datahive convert-annotations-template --source <path-or-repo> --output labels.csv
datahive convert samples --source <path-or-repo> \
  --lab-id <lab> --operator-name <who-ran> --annotator-name <who-labelled> \
  --attachment-id valve_ball --strategy prehensile --annotations labels.csv
```

It resamples below-100 Hz sources up to the target rate (marking the arrays `estimated`),
extracts one video per profile camera, writes through `EpisodeWriter`, and validates every
episode it writes. It refuses to invent labels: pass `--annotations`, or `--assume-success`
to record an explicit assumption that must be reviewed before submission.

For any other source format, write each episode through the library so header, names and
profile snapshot are right:

```python
from pathlib import Path
from datahive.episode import EpisodeWriter

samples = Path("samples")
with EpisodeWriter(samples, session_id, episode_id, trial_id="7",
                   task_ids=["valve_ball"], lab_id="mylab",
                   policy="teleop_spacemouse") as w:        # profile loaded from samples/
    for t, q, qd, tau, pose, grip, cmd in my_rows:
        w.append_proprioception(
            timestamp=t, joint_position=q, joint_velocity=qd,
            joint_torque_or_current=tau, ee_pose=pose, ee_state=grip,
            provenance={"joint_position": "measured", "ee_pose": "estimated"},
        )
        w.append_command(timestamp=t, target=cmd, control_mode="joint_position")
    for cam_name, mp4 in my_videos.items():
        w.attach_video(cam_name, mp4)                        # cam_name must be in the profile
```

Conversion checklist:

1. Timestamps to monotonic **seconds** (not ms/ns), starting anywhere, strictly increasing.
2. Align states and commands using the source clocks. Document synchronization, resampling
   and native rates. Duplicating slow sensor readings does not create a 100 Hz measurement.
   Retain original wrench timestamps with the source data when alignment is needed.
3. Units: joints in rad, rad/s, N*m; `ee_pose` position in metres. Convert, do not relabel.
   The bundled SO-101 converter profile declares `source_joint_units: degrees` and converts arm
   joints to radians; pass `--source-joint-units` when a profile does not declare it.
4. Video: transcode to a matching resolution/fps across cameras and trim/pad so duration
   matches the state stream (`ffmpeg -i in.mp4 -vf scale=640:480 -r 30 -c:v libx264 out.mp4`).
5. Task id: map to one of the 13 `attachment_id`s. Ask if unclear.
6. `profile` argument: pass one only if the episode came from a different rig than
   `samples/robot_profile.yaml`.

Ask the user where each value came from when a mapping is not obvious; do not guess frames,
units or joint order.

## Reading a file back

```python
from datahive.episode import read_header, episode_stats, episode_dataset_info
read_header(Path("samples/S/episodes/E.h5"))    # EpisodeHeader
episode_stats(path)          # n_steps, duration_s, sample_rate_hz
episode_dataset_info(path)   # shape / dtype / provenance per dataset
```
