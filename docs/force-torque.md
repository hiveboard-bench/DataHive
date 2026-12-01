# Force–torque recording and part variability

DataHive can record an optional six-axis end-effector wrench alongside robot states,
commands and camera recordings. Use it to investigate the forces and torques needed to
operate HiveBoard mechanisms, including the effect of print tolerances and friction rings.

This guide covers:

- [Recording format and sensor metadata](#recording-format-and-sensor-metadata)
- [Recording an episode](#recording-an-episode)
- [Designing a variability experiment](#designing-a-variability-experiment)
- [Coordinate frames and analysis](#coordinate-frames-and-analysis)
- [Task variants, uploads and validation](#task-variants-uploads-and-validation)

DataHive stores and checks recordings. It does not estimate a wrench from joint torques,
calibrate a sensor, control contact forces, or compute part-variability statistics. A robot
adapter must supply the measurements or an existing model-based estimate.

## Recording format and sensor metadata

`EpisodeWriter.append_proprioception(ee_wrench=...)` writes
`/observations/robot_states/ee_wrench` with shape `(N, 6)`. Each row contains
`[fx, fy, fz, tx, ty, tz]`, in newtons and newton-metres. Convert other units before recording.
Each wrench row shares the timestamp of its robot-state row. Supply it on every state sample
in an episode, or omit it for the whole episode. Missing samples must not be replaced with zeros.

Describe the source in `robot_profile.yaml`, or in the Robot Profile panel. For example,
this block describes a wrist sensor whose output is expressed at its own origin and axes:

```yaml
force_torque_sensor:
  type: wrist_ft
  model: "<sensor model>"
  frame: sensor
  reference_point: sensor
  sign_convention: environment_on_robot
  gravity_compensated: false
  source: "<API field or ROS topic, driver and firmware versions>"
  frame_description: "<sensor frame name, axis directions and transform from TCP to sensor>"
  sample_rate_hz: 100
  filtering: "<native sensor filtering and any additional filtering, or unknown>"
  calibration: "<calibration date/method, configured payload mass and centre of mass>"
```

Replace the example values with the actual configuration. The block is optional. Once any
field is filled, `type`, `frame`, `reference_point` and `sign_convention` are required.

| Field | Meaning |
|---|---|
| `type` | `wrist_ft` for a physical wrist sensor, or `joint_torque_estimate` for a Cartesian wrench estimated from joint torques |
| `frame` | Coordinate axes in which the six components are expressed |
| `reference_point` | Origin about which the three moments are measured |
| `sign_convention` | `environment_on_robot` or `robot_on_environment` |
| `gravity_compensated` | Whether the output compensates for tool weight as the tool orientation changes. Omit when unknown |
| `source` | Exact API field/topic and software or firmware version |
| `frame_description` | Frame names, axis directions, transform convention and offsets. Required when a frame or origin is `custom` |
| `sample_rate_hz` | Native sensor or estimator output rate, which can differ from the robot control rate |
| `filtering` | Native filtering and any filtering added during acquisition or conversion |
| `calibration` | Sensor calibration and payload settings. Put trial-specific tare details in `measurement_context` |

Both `frame` and `reference_point` accept `tcp`, `flange`, `sensor`, `base`, `stiffness`, or
`custom`. These labels alone do not define a transform. Record the actual frame definitions
and offsets, including any tool extension. If the transform changes, retain its time history
with the source recording and identify it in `measurement_context`.

Set dataset provenance explicitly to `measured` for `wrist_ft` and `estimated` for
`joint_torque_estimate`. For this field, provenance identifies the measurement source.
Describe filtering separately, including filtering already applied by the robot. Preserve
native readings when available. Do not label a filtered vendor output as unfiltered.

A one-pose tare removes the offset at that pose. It does not compensate changing tool weight
when the wrist rotates. Report the tare pose, time, averaging interval and whether the tool
held a part. Keep a copy of the original output when applying additional compensation offline.

Check the driver documentation before choosing frames:

- [libfranka RobotState](https://frankarobotics.github.io/libfranka/latest/structfranka_1_1RobotState.html)
  defines `O_F_ext_hat_K` as an estimated external wrench at the stiffness-frame origin,
  expressed in base axes. `K_F_ext_hat_K` uses stiffness-frame axes. Record the relevant
  `EE_T_K` and tool transforms. These signals use `type: joint_torque_estimate`.
- [UR PolyScope X 10.10 `get_tcp_force()`](https://www.universal-robots.com/manuals/EN/HTML/SW10_10/Content/prod-scriptmanual/all_scripts/get_tcp_force.htm)
  describes the wrench at the flange origin in base axes. Verify the documentation for the
  installed firmware and the actual API used. A function name containing “TCP” does not
  establish the moment reference point.

## Recording an episode

Keep the rig configuration in the profile. Use the optional `measurement_context` header
object for per-episode information such as specimen ID, condition, dimensions, tare and
analysis intervals. This is a JSON object with experiment-defined keys. DataHive checks JSON
serializability and finite numeric values, but does not prescribe its contents or certify
measurement completeness.

The following fragment belongs inside an existing robot integration. `samples` contains
real, synchronized state measurements and commanded actions from that integration:

```python
from pathlib import Path
from datahive.episode import EpisodeWriter

context = {
    "experiment_id": "valve_friction_v1",
    "protocol_revision": "1",
    "specimen_id": "labA_valve_003",
    "print_batch_id": "labA_batch_02",
    "condition_id": "ball_valve_360_ring_medium",
    "ring": {"cad_revision": "<commit and filename>", "thickness_mm": 1.50},
    "repetition": 1,
    "motion": {"direction": "positive_about_stem", "target_angle_deg": 90,
               "commanded_speed_deg_s": 10},
    "tare": {"method": "<actual method>", "timestamp_s": 0.0,
             "pose_description": "<no-contact tool pose and held part>"},
}

with EpisodeWriter(
    Path("samples"), "valve_study", "valve_003_r1",
    trial_id="1", task_ids=["valve_ball"], lab_id="labA",
    task_variant="other",
    task_variant_notes="360-degree valve with medium ring. Start at the marked zero angle, "
                       "turn 90 degrees at 10 deg/s. Success: reach the target without slip. "
                       "Trial timeout: 30 s. Includes stationary baseline intervals.",
    measurement_context=context,
) as writer:
    for sample in samples:
        writer.append_proprioception(
            timestamp=sample.time_s,
            joint_position=sample.joint_position,
            ee_pose=sample.tcp_pose,
            ee_state=sample.gripper_state,
            ee_wrench=sample.wrench,
            provenance={"joint_position": "measured", "ee_pose": "estimated",
                        "ee_state": "measured", "ee_wrench": "measured"},
        )
        writer.append_command(timestamp=sample.time_s, target=sample.command,
                              control_mode="joint_position")
    for camera_name, video_path in videos.items():
        writer.attach_video(camera_name, video_path)
```

Use the robot's actual action space, control mode, pose representation and signal provenance.
`CollectClient.new_writer(...)` also accepts `task_variant`, `task_variant_notes` and
`measurement_context` for automatic collection. Read the metadata back with
`read_header(path).measurement_context`.

Record states and commands at the existing DataHive submission rate of at least 100 Hz.
Use a common clock and document acquisition latency, any synchronization offsets and the
native wrench rate. Repeating a slower sensor reading at 100 Hz does not create new
measurements. Keep the original sensor timestamps in the source recording if alignment or
resampling is necessary, and document the method. This version supports one aligned wrench
stream per episode, without a separate wrench timestamp dataset.

Keep synchronized external-camera recordings of every trial. Complete DataHive episodes
still require real commanded actions and a video for every profile camera. A force-only
CSV or ROS bag remains useful for the measurement study, but is not a complete DataHive
learning episode. Retain it as source data. Do not fabricate actions to pass validation.

## Designing a variability experiment

Repeated trials on one part measure repeatability under that setup. To estimate variation
between printed parts, test multiple independently printed specimens and retain their IDs.
Five trials on one specimen are five repetitions of that specimen.

A cross-laboratory comparison also contains effects from the robot, controller, tool,
sensing, operator and calibration. To attribute differences to fabrication, control these
factors where possible, use shared reference specimens or fixtures, and report the remaining
confounding factors. Analyze specimens and laboratories as separate levels. Individual
100 Hz samples are not independent experimental repetitions.

### Preparation

1. Record the CAD revision, printer, material and batch, nozzle, layer height, walls, infill,
   print orientation, date and post-processing. For an unlubricated comparison, use no
   lubricant and record that choice. Identify every mechanism and friction ring separately.
2. Measure relevant dimensions with calipers. For a valve, include ring thickness and fit
   dimensions. For other mechanisms, include the cell width across flats, drawer/housing
   clearance or peg diameter as appropriate. Record instrument resolution and repeat readings.
3. Secure the board in a known mounting orientation. Use horizontal mounting for the proposed
   initial comparison, and keep other orientations as separate conditions.
4. Determine the board pose in the robot base frame. A rigid registration needs at least
   three non-collinear point correspondences, or a calibrated marker pose with a known
   marker-to-board transform. Two touched points alone do not determine a full 6D pose.
   Define the mechanism axis, its origin and the tool contact point as well.
5. Specify direction, displacement, speed, acceleration, grasp/contact location, controller,
   gains and payload settings before collecting data. “Usual speed” is insufficient for a
   controlled comparison. Record both commanded motion and observed motion.

### Suggested initial conditions

These are characterization conditions to agree with participating labs. They do not add
new official benchmark tasks. Use the current task registry for standard evaluations.

| Mechanism | Characterization condition | Quantities to examine |
|---|---|---|
| Ball valve, no friction ring | Defined 90° lever sweep from a marked initial angle | Torque about the stem, angle reached |
| Ball valve, specified friction ring | Same trajectory, direction and contact point | Change in stem torque, angle reached |
| Large gate valve | Defined handwheel rotation matching the selected protocol | Stem torque and rotation |
| Circuit breaker | Defined toggle transition | Directional contact force and toggle travel |
| Button with cover | Open cover, then press button, with separate analysis intervals | Cover-opening force and button force/stroke |
| Light bulb, M8 nut, M30 nut, threaded peg (optional) | Defined pre-engagement depth followed by a prescribed turn | Running torque and rotation over the engaged thread |

For a freely rotating 360° ball-valve variant, a 90° target must come from a measured angle
or reference marks. There is no quarter-turn mechanical stop to establish completion.
Record the exact valve design and ring file/revision. “Ring 2” alone is ambiguous if files
or thicknesses change.

Pre-engaged threading trials are `task_variant: other`. State the engagement depth or number
of turns, direction and target rotation. Check the available travel before choosing a full
turn. These trials characterize running torque over the engaged thread. They do not measure
alignment, initial thread engagement, or successful completion of the standard insertion task.

Start with five repetitions per specimen and condition, then choose additional specimens and
repetitions based on the observed spread and the study question. The 65-trial requirement
applies to a complete benchmark evaluation (13 conditions, five trials each). A characterization
study or dataset contribution can contain a different number of episodes.

Counterbalance or randomize condition order where feasible. Running every no-ring trial
before every ring trial can confound the ring effect with wear or heating. Record run-in
cycles, trial order, ring changes and accumulated use. Keep failed trials and document slip,
regrasps and other departures from the intended motion.

### Trial sequence

1. Reset the mechanism to the prescribed initial state. Move to a repeatable no-contact pose.
2. Tare using the declared method and payload configuration. Start synchronized recording.
3. Record a stationary no-contact baseline, for example 2 s.
4. Execute the prescribed motion while recording wrench, pose, gripper state, actions and video.
5. Withdraw to a declared no-contact pose and record a second stationary baseline.
6. Stop recording. Annotate the outcome, attempts, regrasps and departures from the protocol.

Store the contact/motion interval boundaries in `measurement_context`, using the same clock
as the robot-state timestamps. Use a consistent rule for finding those intervals. Baseline,
approach, withdrawal, impacts and regrasps should be identifiable in the retained recording.
For a standard benchmark evaluation, retain its prescribed timing and start-state rules.
Use separate characterization episodes when the sequence or timing differs.

## Coordinate frames and analysis

Force components and moments depend on coordinate axes. Moments also depend on the origin.
A coordinate rotation alone cannot move a wrench from the sensor origin to a valve stem.
For a wrench expressed in sensor axes S about point P, its representation in base axes B
about point A is:

```text
F_B     = R_BS F_S
M_B_A   = R_BS M_S_P + (p_B_P - p_B_A) × F_B
T_axis  = axis_B · M_B_A
```

Here `R_BS` rotates vectors from S to B, positions are in metres, and `axis_B` is a unit
vector defining the positive mechanism axis. Use time-varying transforms when the wrist
moves. Account for the declared action–reaction sign. A wrist wrench includes other tool
contacts and dynamic effects, so interpreting its projection as mechanism resistance requires
the corresponding contact and motion assumptions.

Compute metrics within documented motion intervals. State whether a peak is signed,
absolute or a vector norm, and whether a mean is time-weighted or displacement-weighted.
For irregular sampling, use the timestamps when computing time averages. Retain the source
signal and state any analysis filter and cutoff. Compare like directions, speeds, contact
positions and mechanism travel.

TCP travel does not necessarily equal mechanism travel when there is slip, regrasping,
compliance or a changing contact point. Use an encoder, calibrated visual measurement, or
a justified kinematic relationship to obtain valve angle or button stroke. Report the
measurement method and uncertainty. Separate within-specimen repeatability, between-specimen
variation and between-laboratory differences in the results.

## Task variants, uploads and validation

- New `EpisodeWriter` recordings default to `task_variant: standard`. Set `other` explicitly
  whenever the task's initial state, target, success criterion or timing rules change.
  `task_variant_notes` is mandatory for `other` and should define those changes and the timeout.
- Legacy files without the field remain **unspecified**. Check their protocol before treating
  them as standard benchmark results. The file format remains `datahive_episode_v1` because
  these fields and the wrench stream are optional additions.
- The Runner and Annotate upload forms can preserve the recorded variant or explicitly set
  it. Sensor metadata, measurement context, units, pose representation, controller settings and fabrication details
  already present in an HDF5 file survive upload. Missing metadata falls back to the current
  profile, so verify the profile matches the recording before importing a bare HDF5 file.
- Annotate shows the variant's description as its task goal. Standard stage requirements and
  task timeouts are not applied to `other` episodes. General duration and recording-consistency
  checks still apply. The operator must assess the stated variant target and timeout.
- The browser stopwatch still follows the selected standard task's timeout. For a different
  timing protocol, use the robot recorder and upload the episode for annotation.
- Wrench validation checks `(N, 6)` shape, finite values, row alignment, declared sensor metadata
  and source provenance. It does not verify frame transforms, calibration, native sensor
  bandwidth or physical success.
- Variant information lives in the HDF5 header. When analyzing `trials_<session>.csv`, join each
  row to its episode using `session_id` and `trial_id`, then select the intended variants and
  conditions. Do not pool `other` or unverified legacy episodes into standard benchmark results.

Run `datahive check <episode_id>`, review the recording and annotation, then run
`datahive validate <episode_id>` before upload. Validation checks the dataset format and
consistency. Measurement validity still depends on the documented acquisition setup.
