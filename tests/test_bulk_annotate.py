from __future__ import annotations

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from datahive import ops
from datahive.annotate import (
    bulk_annotate_episodes,
    is_annotated,
    read_annotation_sheet,
    write_annotation_sheet,
)
from datahive.cli import app
from datahive.interface.app import create_app
from datahive.paths import trials_csv_path
from datahive.trials import read_rows

from conftest import make_episode
from test_api import _fill_profile

SUCCESS = {"outcome": "success", "strategy": "prehensile", "operator_name": "Op", "annotator_name": "Ann"}


def _three_episodes(samples_root, session="sess1"):
    profile = _fill_profile(samples_root)
    for i in range(1, 4):
        make_episode(samples_root, session, f"ep{i}", trial_id=f"t{i}", profile=profile)
    return profile


def test_bulk_annotate_applies_shared_fields_and_per_episode_defaults(samples_root):
    _three_episodes(samples_root)
    results = bulk_annotate_episodes(samples_root, ["ep1", "ep2", "ep3"], SUCCESS)

    assert [r["status"] for r in results] == ["annotated"] * 3
    assert all(r["validated"] for r in results), results
    rows = {r["trial_id"]: r for r in read_rows(trials_csv_path(samples_root, "sess1"))}
    assert set(rows) == {"t1", "t2", "t3"}
    for row in rows.values():
        assert row["outcome"] == "success"
        assert row["attachment_id"] == "insert_peg"  # the task the episode was recorded for
        assert float(row["completion_time_s"]) > 0  # from each episode's own HDF5
    assert {e.status for e in ops.list_episodes(samples_root)} == {"validated"}


def test_bulk_annotate_skips_annotated_unless_overwrite(samples_root):
    _three_episodes(samples_root)
    bulk_annotate_episodes(samples_root, ["ep1"], SUCCESS)

    results = bulk_annotate_episodes(samples_root, ["ep1", "ep2"], {**SUCCESS, "outcome": "fail", "failure_cause": "slip"})
    assert [r["status"] for r in results] == ["skipped", "annotated"]
    rows = {r["trial_id"]: r for r in read_rows(trials_csv_path(samples_root, "sess1"))}
    assert rows["t1"]["outcome"] == "success"
    assert rows["t2"]["outcome"] == "fail"
    assert rows["t2"]["completion_time_s"] == ""

    results = bulk_annotate_episodes(samples_root, ["ep1"], {**SUCCESS, "outcome": "fail", "failure_cause": "slip"}, overwrite=True)
    assert results[0]["status"] == "annotated"
    rows = {r["trial_id"]: r for r in read_rows(trials_csv_path(samples_root, "sess1"))}
    assert rows["t1"]["outcome"] == "fail"


def test_bulk_annotate_reports_failures_without_aborting(samples_root):
    profile = _fill_profile(samples_root)
    make_episode(samples_root, "sess1", "ep1", trial_id="t1", profile=profile)
    make_episode(samples_root, "sess1", "dup", trial_id="t1", profile=profile)
    make_episode(samples_root, "sess1", "ep2", trial_id="t2", profile=profile)

    results = bulk_annotate_episodes(
        samples_root, ["ep1", "dup", "missing", "ep2"], SUCCESS,
        per_episode={"ep2": {"outcome": "fail"}},  # no failure_cause: invalid
    )
    by_id = {r["episode_id"]: r for r in results}
    assert by_id["ep1"]["status"] == "annotated"
    assert by_id["dup"]["status"] == "failed" and "shares trial_id" in by_id["dup"]["error"]
    assert by_id["missing"]["status"] == "failed"
    assert by_id["ep2"]["status"] == "failed" and "failure_cause" in by_id["ep2"]["error"]
    assert not is_annotated(samples_root, "ep2")


def test_bulk_annotate_defaults_annotator_to_operator_and_needs_real_operator(samples_root):
    _three_episodes(samples_root)
    results = bulk_annotate_episodes(samples_root, ["ep1", "ep2"], {**SUCCESS, "annotator_name": "", "operator_name": "Amy"},
                                     per_episode={"ep2": {"annotator_name": "Ann", "operator_name": "Unassigned"}})
    assert results[0]["status"] == "annotated", results
    rows = {r["trial_id"]: r for r in read_rows(trials_csv_path(samples_root, "sess1"))}
    assert rows["t1"]["annotator_name"] == "Amy"
    assert results[1]["status"] == "failed" and "operator_name" in results[1]["error"]


def test_bulk_annotate_fills_last_stage_for_composed_success(samples_root):
    _three_episodes(samples_root)
    results = bulk_annotate_episodes(samples_root, ["ep1", "ep2"], {**SUCCESS, "attachment_id": "button"},
                                     per_episode={"ep2": {"outcome": "fail", "failure_cause": "slip", "stage_reached": 1}})
    assert [r["status"] for r in results] == ["annotated", "annotated"], results
    rows = {r["trial_id"]: r for r in read_rows(trials_csv_path(samples_root, "sess1"))}
    assert rows["t1"]["stage_reached"] == "2"
    assert rows["t2"]["stage_reached"] == "1"


def test_annotation_sheet_round_trip(samples_root, tmp_path):
    _three_episodes(samples_root)
    sheet = tmp_path / "sheet.csv"
    assert write_annotation_sheet(samples_root, ["ep1", "ep2"], sheet, {"strategy": "prehensile"}) == 2

    text = sheet.read_text().splitlines()
    assert text[0].startswith("episode_id,session_id,trial_id,duration_s,attachment_id,outcome")
    # Fill in the outcome for ep1 only; ep2 stays blank.
    text[1] = text[1].replace("insert_peg,,", "insert_peg,fail,slip", 1)
    sheet.write_text("\n".join(text) + "\n")

    values = read_annotation_sheet(sheet)
    assert values["ep1"]["outcome"] == "fail"
    assert values["ep1"]["failure_cause"] == "slip"
    assert "outcome" not in values["ep2"]


def test_bulk_annotate_api(samples_root):
    _three_episodes(samples_root)
    client = TestClient(create_app(samples_root))
    resp = client.post("/api/episodes/bulk-annotate", json={
        "episode_ids": ["ep1", "ep2"],
        "fields": {**SUCCESS, "operator_name": "", "completion_time_s": 99.0},
    })
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert [r["status"] for r in results] == ["failed", "failed"]  # no operator and no Runner session
    assert "operator_name" in results[0]["error"]

    resp = client.post("/api/episodes/bulk-annotate", json={"episode_ids": ["ep1", "ep2"], "fields": SUCCESS})
    results = resp.json()["results"]
    assert [r["status"] for r in results] == ["annotated", "annotated"]
    rows = {r["trial_id"]: r for r in read_rows(trials_csv_path(samples_root, "sess1"))}
    assert float(rows["t1"]["completion_time_s"]) != 99.0


def test_bulk_annotate_cli_session_and_sheet(samples_root, tmp_path):
    _three_episodes(samples_root)
    runner = CliRunner()
    base = ["bulk-annotate", "--samples", str(samples_root)]

    r = runner.invoke(app, base)
    assert r.exit_code == 1 and "Choose the episodes" in r.output

    sheet = tmp_path / "labels.csv"
    r = runner.invoke(app, [*base, "--session", "sess1", "--template", str(sheet),
                            "--strategy", "prehensile", "--operator-name", "Op", "--annotator-name", "Ann"])
    assert r.exit_code == 0, r.output
    lines = sheet.read_text().splitlines()
    assert len(lines) == 4

    r = runner.invoke(app, [*base, "--sheet", str(sheet), "--yes"])
    assert r.exit_code == 1 and "no outcome" in r.output

    r = runner.invoke(app, [*base, "--sheet", str(sheet), "--outcome", "success", "--yes"])
    assert r.exit_code == 0, r.output
    assert "3 annotated" in r.output
    assert all(is_annotated(samples_root, f"ep{i}") for i in range(1, 4))

    r = runner.invoke(app, [*base, "--session", "sess1", "--outcome", "success", "--strategy", "prehensile",
                            "--operator-name", "Op", "--annotator-name", "Ann", "--yes"])
    assert r.exit_code == 0 and "No episodes to annotate" in r.output


def test_episode_list_reports_annotated_flag_for_unannotated_filter(samples_root):
    _three_episodes(samples_root)
    bulk_annotate_episodes(samples_root, ["ep2"], SUCCESS, validate_after=False)
    client = TestClient(create_app(samples_root))
    flags = {e["episode_id"]: e["annotated"] for e in client.get("/api/episodes").json()}
    # ep2 is annotated but not validated: its status is still "recorded", so the flag is what tells them apart.
    assert flags == {"ep1": False, "ep2": True, "ep3": False}
    assert {e["status"] for e in client.get("/api/episodes").json()} == {"recorded"}


def test_hub_delete_skips_files_already_gone(config):
    """A file deleted on the Hub by hand must not block deleting the episode locally."""
    from huggingface_hub.utils import HfHubHTTPError

    from datahive.hub import Hub

    class Api:
        files = {"s/episodes/a.h5", "s/episodes/a_wrist.mp4"}
        commits: list = []

        def create_commit(self, *, repo_id, repo_type, operations, commit_message):
            paths = [op.path_in_repo for op in operations]
            if any(p not in self.files for p in paths):
                import httpx

                response = httpx.Response(404, request=httpx.Request("POST", "https://huggingface.co/api/x"))
                raise HfHubHTTPError("Entry Not Found", response=response)
            self.commits.append(paths)
            return "ok"

        def list_repo_files(self, *, repo_id, repo_type):
            return sorted(self.files)

    hub = Hub(config, api=Api())
    assert hub.delete_paths(["s/episodes/a.h5", "s/episodes/gone.h5", "s/episodes/a_wrist.mp4"], commit_message="d") == "ok"
    assert Api.commits == [["s/episodes/a.h5", "s/episodes/a_wrist.mp4"]]
    assert hub.delete_paths(["s/episodes/gone.h5"], commit_message="d") == ""
