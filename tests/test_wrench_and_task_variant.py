"""Optional end-effector wrench (ee_wrench + force_torque_sensor) and the task_variant header field."""

from __future__ import annotations

import numpy as np
import pytest
import yaml

from datahive.check import check_episode
from datahive.episode import EpisodeWriter, read_header, read_trajectory
from datahive.profile import (
    SKELETON,
    force_torque_sensor_problems,
    incompleteness_problems,
    load_profile,
    normalize_profile,
    profile_path,
)
from datahive.runner import _str_attr

from conftest import make_episode

FTS = {"type": "wrist_ft", "model": "ATI Mini45", "frame": "tcp", "reference_point": "tcp", "gravity_compensated": True, "sign_convention": "environment_on_robot"}
PROV = {"joint_position": "measured", "ee_pose": "estimated", "ee_wrench": "measured"}


def _with_sensor(samples_root, fts=FTS):
    path = profile_path(samples_root)
    data = yaml.safe_load(path.read_text())
    data["force_torque_sensor"] = fts
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return load_profile(samples_root)


def _record(samples_root, profile, *, episode_id="ep_w", wrench_width=6, n=200, rate=100.0, **writer_kw):
    w = EpisodeWriter(samples_root, "sess1", episode_id, trial_id="1", task_ids=["valve_ball"],
                      lab_id="lab_test", profile=profile, **writer_kw)
    for t in np.arange(n) / rate:
        w.append_proprioception(timestamp=float(t), joint_position=np.zeros(6), ee_pose=np.zeros(7),
                                ee_state=np.array([1.0]), provenance=PROV,
                                **({"ee_wrench": np.arange(6, dtype=float)} if wrench_width else {}))
        w.append_command(timestamp=float(t), target=np.zeros(7), control_mode="joint_position")
    w.close()
    return w


# ---- profile: the sensor block is optional ------------------------------------------------

def test_skeleton_has_empty_sensor_block_and_wrench_units():
    assert {"type", "model", "frame", "reference_point", "gravity_compensated", "sign_convention"} <= set(SKELETON["force_torque_sensor"])
    assert all(v is None for v in SKELETON["force_torque_sensor"].values())
    assert "ee_wrench" in SKELETON["units_and_frames"]


def test_profile_without_sensor_is_still_complete(filled_profile, samples_root):
    raw = yaml.safe_load(profile_path(samples_root).read_text())
    assert incompleteness_problems(raw) == []
    assert filled_profile.force_torque_sensor == {}


@pytest.mark.parametrize("fts,expect", [
    ({"type": "wrist_ft"}, ["frame", "reference_point"]),
    ({**FTS, "frame": "world"}, ["frame is 'world'"]),
    ({**FTS, "gravity_compensated": "maybe"}, ["gravity_compensated"]),
    ({**FTS, "rate": 500}, ["unknown field"]),
])
def test_partly_filled_sensor_block_is_flagged(fts, expect):
    msgs = " ".join(force_torque_sensor_problems(fts))
    for e in expect:
        assert e in msgs


def test_sensor_block_full_or_empty_passes():
    assert force_torque_sensor_problems(FTS) == []
    assert force_torque_sensor_problems(SKELETON["force_torque_sensor"]) == []
    assert force_torque_sensor_problems(None) == []


def test_web_form_strings_are_normalized():
    out = normalize_profile({"force_torque_sensor": {"type": "wrist_ft", "model": " ATI ", "frame": "tcp",
                                                     "reference_point": "tcp", "gravity_compensated": "true"}})
    assert out["force_torque_sensor"]["gravity_compensated"] is True
    assert out["force_torque_sensor"]["model"] == "ATI"


# ---- episodes: ee_wrench is recorded, snapshotted and checked ------------------------------

def test_wrench_is_written_and_sensor_snapshotted(filled_profile, samples_root):
    profile = _with_sensor(samples_root)
    w = _record(samples_root, profile)
    header = read_header(w.paths.h5)
    assert header.force_torque_sensor["frame"] == "tcp"
    traj = read_trajectory(w.paths.h5, fields=["ee_wrench"])
    assert np.asarray(traj["ee_wrench"]).shape == (200, 6)
    problems = check_episode(samples_root, "ep_w")["problems"]
    assert not any("wrench" in p or "force_torque" in p for p in problems), problems


def test_episode_without_wrench_is_unaffected(filled_profile, samples_root):
    make_episode(samples_root, "sess1", "ep_plain", profile=filled_profile)
    report = check_episode(samples_root, "ep_plain")
    assert not any("wrench" in p or "force_torque" in p for p in report["problems"])


def test_wrench_without_sensor_description_is_a_problem(filled_profile, samples_root):
    _record(samples_root, filled_profile, episode_id="ep_nosensor")
    report = check_episode(samples_root, "ep_nosensor")
    assert any("ee_wrench is recorded but" in p for p in report["problems"])


def test_wrong_wrench_width_is_refused(filled_profile, samples_root):
    profile = _with_sensor(samples_root)
    w = EpisodeWriter(samples_root, "sess1", "ep_bad", trial_id="1", task_ids=["valve_ball"],
                      lab_id="lab_test", profile=profile)
    with pytest.raises(ValueError, match="six values"):
        w.append_proprioception(timestamp=0.0, ee_wrench=[1.0, 2.0, 3.0], provenance=PROV)
    w.close()


# ---- task_variant ---------------------------------------------------------------------------

def test_task_variant_defaults_to_standard(filled_profile, samples_root):
    w = _record(samples_root, filled_profile, episode_id="ep_std", wrench_width=0)
    header = read_header(w.paths.h5)
    assert header.task_variant == "standard" and header.task_variant_notes is None


def test_task_variant_other_with_notes(filled_profile, samples_root):
    w = _record(samples_root, filled_profile, episode_id="ep_other", wrench_width=0,
                task_variant="other", task_variant_notes="Nut started one turn on the thread; turned 360 deg.")
    header = read_header(w.paths.h5)
    assert header.task_variant == "other" and "360" in header.task_variant_notes


def test_task_variant_other_needs_notes(filled_profile, samples_root):
    with pytest.raises(ValueError, match="task_variant_notes is required"):
        EpisodeWriter(samples_root, "sess1", "ep_x", trial_id="1", task_ids=["valve_ball"], lab_id="lab_test",
                      profile=filled_profile, task_variant="other")


def test_unknown_task_variant_is_refused(filled_profile, samples_root):
    with pytest.raises(ValueError):
        EpisodeWriter(samples_root, "sess1", "ep_y", trial_id="1", task_ids=["valve_ball"], lab_id="lab_test",
                      profile=filled_profile, task_variant="variability")


def test_legacy_header_without_task_variant_reads(filled_profile, samples_root):
    import h5py

    path = make_episode(samples_root, "sess1", "ep_legacy", profile=filled_profile)
    with h5py.File(path, "a") as f:
        for key in ("task_variant", "task_variant_notes", "force_torque_sensor"):
            if key in f.attrs:
                del f.attrs[key]
    header = read_header(path)
    assert header.task_variant is None and header.force_torque_sensor == {}


def test_runner_keeps_uploaded_task_variant():
    assert _str_attr({"task_variant": "other"}, "task_variant") == "other"
    assert _str_attr({"task_variant": b"other"}, "task_variant") == "other"
    assert _str_attr({"task_variant": ""}, "task_variant") is None
    assert _str_attr({}, "task_variant") is None


# ---- web interface: the sensor block survives a profile save ---------------------------------

def test_profile_api_round_trips_sensor_block(samples_root):
    from fastapi.testclient import TestClient
    from datahive.interface.app import create_app

    client = TestClient(create_app(samples_root))
    client.post("/api/profile")
    payload = {
        "manipulator": {"model": "TestArm", "joint_names": [f"j{i}" for i in range(6)]},
        "end_effector": {"type": "gripper", "actuated_dof": 1, "command_modality": "position"},
        "low_level": {"mode": "stock"}, "policy": "teleop_spacemouse",
        "cameras": [{"name": "external", "resolution": "1280x720", "fps": 30}],
        "board_fabrication": {"calibration_notes": "Ring 2 1.50 mm; board centre (0.40, 0.60, 0.02) m in base frame"},
        "force_torque_sensor": {"type": "wrist_ft", "model": "UR built-in", "frame": "tcp",
                                "reference_point": "tcp", "gravity_compensated": "false", "sign_convention": "environment_on_robot"},
        "robot_name": "TestArm", "gripper_name": "g", "is_biarm": False, "uses_mobile_base": False,
        "control_freq": 100, "action_space": ["joint_position", "gripper_binary"],
        "action_joint_names": [f"j{i}" for i in range(6)],
    }
    body = client.put("/api/profile", json=payload).json()
    assert body["problems"] == []
    assert body["profile"]["force_torque_sensor"]["gravity_compensated"] is False
    assert load_profile(samples_root).force_torque_sensor["model"] == "UR built-in"

    payload["force_torque_sensor"] = {"type": "wrist_ft"}
    body = client.put("/api/profile", json=payload).json()
    assert any("force_torque_sensor.frame" in p for p in body["problems"])


@pytest.mark.parametrize("bad", [np.zeros((2, 3)), [0, 0, 0, 0, 0, np.nan], [np.inf] * 6])
def test_invalid_wrench_does_not_append_a_partial_sample(filled_profile, samples_root, bad):
    profile = _with_sensor(samples_root)
    with EpisodeWriter(samples_root, "s", "bad", trial_id="1", task_ids=["valve_ball"],
                       lab_id="lab_test", profile=profile) as writer:
        with pytest.raises(ValueError):
            writer.append_proprioception(timestamp=0, ee_wrench=bad, provenance=PROV)
        writer.append_proprioception(timestamp=1, ee_wrench=np.zeros(6), provenance=PROV)
    assert np.asarray(read_trajectory(writer.paths.h5, fields=["ee_wrench"])["ee_wrench"]).shape == (1, 6)


@pytest.mark.parametrize("first_has_wrench", [True, False])
def test_wrench_presence_cannot_change_mid_episode(filled_profile, samples_root, first_has_wrench):
    import h5py

    profile = _with_sensor(samples_root)
    with EpisodeWriter(samples_root, "s", "aligned", trial_id="1", task_ids=["valve_ball"],
                       lab_id="lab_test", profile=profile) as writer:
        writer.append_proprioception(timestamp=0, provenance=PROV,
                                     ee_wrench=np.zeros(6) if first_has_wrench else None)
        with pytest.raises(ValueError, match="every robot-state sample"):
            writer.append_proprioception(timestamp=1, provenance=PROV,
                                         ee_wrench=None if first_has_wrench else np.zeros(6))
    with h5py.File(writer.paths.h5) as f:
        assert len(f["observations/robot_states/timestamp"]) == 1


@pytest.mark.parametrize("provenance", [{}, {"ee_wrench": "estimated"}])
def test_wrist_sensor_requires_measured_provenance(filled_profile, samples_root, provenance):
    profile = _with_sensor(samples_root)
    with EpisodeWriter(samples_root, "s", "provenance", trial_id="1", task_ids=["valve_ball"],
                       lab_id="lab_test", profile=profile) as writer:
        with pytest.raises(ValueError, match="provenance"):
            writer.append_proprioception(timestamp=0, ee_wrench=np.zeros(6), provenance=provenance)


def test_joint_torque_estimate_and_context_round_trip(filled_profile, samples_root):
    from datahive.collect import CollectClient

    fts = {**FTS, "type": "joint_torque_estimate", "frame": "base", "reference_point": "stiffness"}
    profile = _with_sensor(samples_root, fts)
    context = {"specimen_id": "valve-002", "ring": {"cad_revision": "abc", "thickness_mm": 1.5}}
    client = CollectClient(samples_root)
    with client.new_writer({"session_id": "s", "trial_id": "1", "attachment_id": "valve_ball", "lab_id": "lab_test"},
                           profile=profile, episode_id="estimate", task_variant="other",
                           task_variant_notes="Repeated 90 degree sweeps", measurement_context=context) as writer:
        writer.append_proprioception(timestamp=0, ee_wrench=np.zeros(6), provenance={"ee_wrench": "estimated"})
    header = read_header(writer.paths.h5)
    assert header.measurement_context == context
    assert header.task_variant == "other"
    assert header.force_torque_sensor == fts


@pytest.mark.parametrize("patch", [
    {"sample_rate_hz": 0}, {"sample_rate_hz": float("nan")}, {"sample_rate_hz": True},
    {"sign_convention": "unknown"}, {"frame": "custom"}, {"source": 42},
    {"gravity_compensated": "maybe"},
])
def test_invalid_measurement_metadata_is_reported_after_normalization(patch):
    normalized = normalize_profile({"force_torque_sensor": {**FTS, **patch}})
    assert force_torque_sensor_problems(normalized["force_torque_sensor"])


def test_measurement_context_rejects_nonfinite_values(filled_profile, samples_root):
    with pytest.raises(ValueError, match="JSON"):
        EpisodeWriter(samples_root, "s", "nan", trial_id="1", task_ids=["valve_ball"], lab_id="lab_test",
                      profile=filled_profile, measurement_context={"thickness_mm": float("nan")})


@pytest.mark.parametrize("shape", [(1, 2, 6), (1, 5)])
def test_checker_rejects_malformed_imported_wrench_even_with_one_sample(filled_profile, samples_root, shape):
    import h5py

    writer = _record(samples_root, _with_sensor(samples_root), n=1)
    with h5py.File(writer.paths.h5, "a") as f:
        group = f["observations/robot_states"]
        del group["ee_wrench"]
        group.create_dataset("ee_wrench", data=np.zeros(shape)).attrs["provenance"] = "measured"
    assert any("shape (N, 6)" in p for p in check_episode(samples_root, "ep_w")["problems"])


def _upload_client(samples_root):
    from fastapi.testclient import TestClient
    from datahive.interface.app import create_app
    from datahive.runner import create_session

    sid = create_session(samples_root, lab_id="lab_test", platform_id="rig-01", operator_name="Op",
                         attachment_ids=["valve_ball"], per_task=1)["session_id"]
    return TestClient(create_app(samples_root)), sid


def test_upload_preserves_recorded_metadata_after_profile_changes(filled_profile, samples_root, tmp_path):
    from conftest import write_test_video

    profile = _with_sensor(samples_root)
    context = {"specimen_id": "v1", "ring_thickness_mm": 1.5}
    profile.gains = {"joint_position": {"kp": [10] * 6, "kd": [1] * 6}}
    profile.board_fabrication = {"printer": "Printer A"}
    original = _record(samples_root, profile, task_variant="other", task_variant_notes="One 90 degree sweep",
                       measurement_context=context)
    payload = original.paths.h5.read_bytes()
    _with_sensor(samples_root, {**FTS, "frame": "base", "reference_point": "flange"})
    client, sid = _upload_client(samples_root)
    url = f"/api/runner/sessions/{sid}/trials/1/episode?partial=true"
    response = client.post(url, files={"h5": ("recording.h5", payload)})
    assert response.status_code == 200, response.text
    path = samples_root / sid / "episodes" / f"{sid}_t1.h5"
    header = read_header(path)
    assert header.force_torque_sensor == FTS
    assert header.measurement_context == context
    assert header.gains == profile.gains
    assert header.board_fabrication == profile.board_fabrication
    assert header.units_and_frames == profile.units_and_frames
    assert header.task_variant == "other"
    # A later video-only upload must retain the same metadata as well.
    video = tmp_path / "camera.mp4"
    write_test_video(video, seconds=1.99)
    response = client.post(url, files={"video:external": ("camera.mp4", video.read_bytes())})
    assert response.status_code == 200, response.text
    assert read_header(path).measurement_context == context
    assert read_header(path).force_torque_sensor == FTS


def test_upload_variant_override_and_invalid_replacement_leave_existing_episode_intact(filled_profile, samples_root):
    import h5py

    original = _record(samples_root, _with_sensor(samples_root))
    client, sid = _upload_client(samples_root)
    url = f"/api/runner/sessions/{sid}/trials/1/episode?partial=true"
    payload = original.paths.h5.read_bytes()
    files = {"h5": ("recording.h5", payload)}
    response = client.post(url, files=files, data={"task_variant": "other"})
    assert response.status_code == 422 and "task_variant_notes" in response.text
    response = client.post(url, files=files, data={"task_variant": "other", "task_variant_notes": "Partial sweep"})
    assert response.status_code == 200, response.text
    path = samples_root / sid / "episodes" / f"{sid}_t1.h5"
    assert read_header(path).task_variant_notes == "Partial sweep"
    previous = path.read_bytes()
    with h5py.File(original.paths.h5, "a") as f:
        f.attrs["force_torque_sensor"] = "{broken JSON"
    response = client.post(url, files={"h5": ("broken.h5", original.paths.h5.read_bytes())})
    assert response.status_code == 422 and "force_torque_sensor" in response.text
    assert path.read_bytes() == previous


def test_legacy_upload_stays_unspecified(filled_profile, samples_root):
    import h5py

    original = _record(samples_root, filled_profile, wrench_width=0)
    with h5py.File(original.paths.h5, "a") as f:
        del f.attrs["task_variant"]
    client, sid = _upload_client(samples_root)
    response = client.post(f"/api/runner/sessions/{sid}/trials/1/episode?partial=true",
                           files={"h5": ("legacy.h5", original.paths.h5.read_bytes())})
    assert response.status_code == 200, response.text
    assert read_header(samples_root / sid / "episodes" / f"{sid}_t1.h5").task_variant is None


def test_protocol_variant_does_not_apply_standard_timeout_or_stages(filled_profile, samples_root):
    from datahive.annotate import annotate_episode
    from datahive.consistency import _annotation_vs_recording
    from datahive.runner import create_session, record_trial

    session = create_session(samples_root, lab_id="lab_test", platform_id="rig-01", operator_name="Op",
                             attachment_ids=["lock"], per_task=1)
    sid = session["session_id"]
    with EpisodeWriter(samples_root, sid, "lock_variant", trial_id="1", task_ids=["lock"], lab_id="lab_test",
                       profile=filled_profile, task_variant="other", task_variant_notes="Preinserted key, repeat turns for 240 s"):
        pass
    fields = {"outcome": "success", "strategy": "prehensile", "completion_time_s": 240,
              "attachment_id": "lock", "operator_name": "Op", "annotator_name": "Op"}
    record_trial(samples_root, sid, "1", fields)
    annotate_episode(samples_root, "lock_variant", fields, validate_after=False)
    problems, warnings = [], []
    _annotation_vs_recording(fields, 240, samples_root, problems, warnings, task_variant="other")
    assert problems == []
    _annotation_vs_recording(fields, 240, samples_root, problems, warnings, task_variant="standard")
    assert any("timeout" in p for p in problems)
