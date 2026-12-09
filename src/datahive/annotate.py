"""`datahive annotate`: fills outcome/failure_cause/etc. for an episode's
trial, shared by the CLI's interactive prompts and the GUI's validation
form (both end up calling `annotate_episode`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import ValidationError

from datahive.attachments import is_composed_assembly
from datahive.episode import read_header
from datahive.errors import AnnotationError
from datahive.paths import resolve_episode_paths
from datahive.schema import ANNOTATION_SCHEMA_CURRENT, TRIAL_COLUMNS, TrialAnnotation
from datahive.trials import upsert_row


def _readable(err: ValidationError) -> str:
    """One line per problem, without pydantic's type codes and doc links."""
    lines = []
    for item in err.errors():
        field = ".".join(str(p) for p in item["loc"])
        msg = str(item["msg"]).removeprefix("Value error, ")
        lines.append(f"{field}: {msg}" if field else msg)
    return "; ".join(lines)


def annotate_episode(
    samples_root: Path, episode_id: str, fields: dict[str, Any], *, validate_after: bool = True
) -> TrialAnnotation:
    """`fields` is a dict of TrialAnnotation column values (trial_id/lab_id/
    platform_id/attachment_id/date are filled in automatically from the
    episode header + config when omitted). Writes the row to trials.csv and,
    by default, runs full validation afterward so the index status reflects
    whether the episode is now `validated`."""
    paths = resolve_episode_paths(samples_root, episode_id)
    header = read_header(paths.h5)

    data = dict(fields)
    data.setdefault("trial_id", header.trial_id)
    data.setdefault("lab_id", header.lab_id)
    data.setdefault("platform_id", header.platform_id)
    if "date" not in data or data["date"] is None:
        from datetime import datetime, timezone

        data["date"] = datetime.now(timezone.utc).date().isoformat()
    for name_field in ("operator_name", "annotator_name", "failure_cause_detail"):
        if data.get(name_field) is None:
            data[name_field] = ""

    if data.get("outcome") == "success" and data.get("completion_time_s") is None:
        from datahive.episode import episode_stats

        duration = episode_stats(paths.h5).get("duration_s")
        if duration is not None:
            data["completion_time_s"] = round(duration, 3)
            data.setdefault("completion_source", "hdf5")

    from datetime import datetime, timezone

    data["annotated_at"] = datetime.now(timezone.utc).isoformat()
    data["schema_version"] = ANNOTATION_SCHEMA_CURRENT

    attachment_id = data.get("attachment_id")
    composed = is_composed_assembly(attachment_id or "", samples_root)
    context = {} if composed is None or header.task_variant == "other" else {"composed_assembly": composed}

    try:
        annotation = TrialAnnotation.model_validate(data, context=context)
    except ValidationError as e:
        raise AnnotationError(f"Invalid annotation: {_readable(e)}") from e
    except Exception as e:
        raise AnnotationError(f"Invalid annotation: {e}") from e

    upsert_row(paths.trials_csv, annotation)
    write_h5_annotation(paths.h5, annotation)

    if validate_after:
        from datahive.validate import validate_episode

        try:
            validate_episode(samples_root, episode_id)
        except Exception:
            pass  
        
    return annotation


def _annotator_key(name: str) -> str:
    return (name or "unknown").strip().replace("/", "_") or "unknown"


def write_h5_annotation(h5_path: Path, annotation: TrialAnnotation) -> None:
    """Stores the annotation inside the episode as
    episode_annotations/<annotator>/ (attrs), stamped with schema_version, so
    the file stays self-describing if trials.csv is lost or the episode moved.
    Also upgrades legacy trajectory group names to the current HDF5 layout."""
    import json

    import h5py
    from datahive.episode import canonicalize_layout, write_video_paths

    row = annotation.to_csv_row()
    key = _annotator_key(annotation.annotator_name)
    with h5py.File(h5_path, "r+") as f:
        canonicalize_layout(f)
        cameras = f.attrs.get("cameras", "[]")
        if isinstance(cameras, bytes):
            cameras = cameras.decode("utf-8")
        try:
            write_video_paths(f, json.loads(cameras))
        except (TypeError, ValueError):
            pass
        root = f.require_group("episode_annotations")
        # Unpack any annotations written by older versions while touching this episode.
        for existing in root.values():
            if "annotation" not in existing.attrs:
                continue
            try:
                old_row = json.loads(existing.attrs["annotation"])
            except (TypeError, ValueError):
                old_row = {}
            for field, value in old_row.items():
                if field in TRIAL_COLUMNS and field not in existing.attrs:
                    existing.attrs[field] = value
            del existing.attrs["annotation"]
        if key in root:
            del root[key]
        grp = root.create_group(key)
        grp.attrs["schema_version"] = annotation.schema_version
        grp.attrs["source"] = "human"
        grp.attrs["timestamp"] = row["annotated_at"]
        for field, value in row.items():
            grp.attrs[field] = value


def read_h5_annotations(h5_path: Path) -> dict[str, dict]:
    """{annotator: row-dict} from the episode file. Groups without a
    schema_version are upcast to the legacy version; nothing is rewritten."""
    import json

    import h5py

    from datahive.schema import ANNOTATION_SCHEMA_LEGACY

    out: dict[str, dict] = {}
    with h5py.File(h5_path, "r") as f:
        root = f.get("episode_annotations")
        if root is None:
            return out
        for name, grp in root.items():
            if "annotation" in grp.attrs:  # Legacy format: all fields packed into one JSON attribute.
                try:
                    row = json.loads(grp.attrs.get("annotation", "{}"))
                except (TypeError, ValueError):
                    row = {}
            else:
                row = {}
                for field in TRIAL_COLUMNS:
                    if field not in grp.attrs:
                        continue
                    value = grp.attrs[field]
                    if isinstance(value, bytes):
                        value = value.decode("utf-8")
                    elif hasattr(value, "item"):
                        value = value.item()
                    row[field] = value
            row["schema_version"] = grp.attrs.get("schema_version") or row.get("schema_version") or ANNOTATION_SCHEMA_LEGACY
            out[name] = row
    return out


# ---- Bulk annotation ---------------------------------------------------------

# Columns of a bulk-annotation sheet. The first block identifies the episode
# (read-only context); the rest are the annotation fields to fill in.
SHEET_CONTEXT_COLUMNS = ("episode_id", "session_id", "trial_id", "duration_s")
SHEET_FIELD_COLUMNS = (
    "attachment_id", "outcome", "failure_cause", "failure_cause_detail", "severity",
    "n_attempts", "n_regrasps", "stage_reached", "strategy",
    "operator_name", "annotator_name", "notes",
)
_INT_FIELDS = ("n_attempts", "n_regrasps", "stage_reached")


def is_annotated(samples_root: Path, episode_id: str) -> bool:
    """True if the episode's trial already has a row in its session's trials.csv."""
    from datahive.trials import get_row

    paths = resolve_episode_paths(samples_root, episode_id)
    header = read_header(paths.h5)
    return get_row(paths.trials_csv, header.trial_id) is not None


def _episode_defaults(samples_root: Path, header) -> dict[str, Any]:
    """Per-episode values a bulk annotation falls back on: the task the
    episode was recorded for and the operator of its Runner session."""
    defaults: dict[str, Any] = {}
    if header.task_ids:
        defaults["attachment_id"] = header.task_ids[0]
    try:
        from datahive.runner import load_session

        operator = load_session(samples_root, header.session_id).get("operator_name", "")
        if operator:
            defaults["operator_name"] = operator
    except Exception:
        pass
    return defaults


def _stage_for(samples_root: Path, header, data: dict[str, Any]) -> None:
    """A shared stage_reached cannot fit episodes of different tasks: drop it
    where the task has no stages, and fill it in for a composed task that
    succeeded (success means every stage was completed)."""
    from datahive.attachments import load_registry

    info = load_registry(samples_root).get(data.get("attachment_id") or "")
    if info is None or header.task_variant == "other":
        return
    if not info.composed_assembly:
        data["stage_reached"] = None
    elif data.get("stage_reached") is None and data.get("outcome") == "success":
        n = info.n_stages or (len(info.stages) if info.stages else None)
        if n:
            data["stage_reached"] = n


def bulk_annotate_episodes(
    samples_root: Path,
    episode_ids: list[str],
    fields: dict[str, Any] | None = None,
    *,
    per_episode: dict[str, dict[str, Any]] | None = None,
    overwrite: bool = False,
    validate_after: bool = True,
) -> list[dict[str, Any]]:
    """Annotates several episodes at once. `fields` applies to every episode;
    `per_episode[episode_id]` overrides it for one episode. Values missing
    from both come from the episode itself: its recorded task, its Runner
    session's operator, its HDF5 duration (completion time on success) and,
    for a composed task that succeeded, its last stage.

    Episodes that already have an annotation are skipped unless `overwrite`.
    One bad episode never aborts the batch: each comes back as a result
    {episode_id, status: annotated|skipped|failed, error, validated,
    validation_error}."""
    from datahive.consistency import is_placeholder_operator
    from datahive.errors import DatahiveError
    from datahive.trials import get_row

    shared = {k: v for k, v in (fields or {}).items() if v not in (None, "")}
    per_episode = per_episode or {}
    seen_trials: dict[tuple[str, str], str] = {}
    results: list[dict[str, Any]] = []

    for episode_id in episode_ids:
        result: dict[str, Any] = {"episode_id": episode_id, "status": "failed", "error": None,
                                  "validated": None, "validation_error": None}
        results.append(result)
        try:
            paths = resolve_episode_paths(samples_root, episode_id)
            header = read_header(paths.h5)

            trial_key = (header.session_id, header.trial_id)
            if trial_key in seen_trials:
                raise AnnotationError(
                    f"shares trial_id '{header.trial_id}' with episode '{seen_trials[trial_key]}' "
                    "in the same session; give each episode its own trial_id"
                )
            seen_trials[trial_key] = episode_id

            if not overwrite and get_row(paths.trials_csv, header.trial_id) is not None:
                result.update(status="skipped", error="already annotated (use overwrite to replace it)")
                continue

            own = {k: v for k, v in per_episode.get(episode_id, {}).items() if v not in (None, "")}
            data = {**_episode_defaults(samples_root, header), **shared, **own}
            if data.get("outcome") != "success":
                data.pop("completion_time_s", None)
                data.pop("completion_source", None)
            _stage_for(samples_root, header, data)

            operator = (data.get("operator_name") or "").strip()
            if not operator or is_placeholder_operator(operator):
                raise AnnotationError("operator_name is required (who actually ran the trial)")
            if not (data.get("annotator_name") or "").strip():
                data["annotator_name"] = operator  # the operator annotates their own trials by default

            annotate_episode(samples_root, episode_id, data, validate_after=False)
            result["status"] = "annotated"
        except DatahiveError as e:
            result["error"] = str(e)
            continue

        if validate_after:
            from datahive.validate import validate_episode

            try:
                validate_episode(samples_root, episode_id)
                result["validated"] = True
            except DatahiveError as e:
                result.update(validated=False, validation_error=str(e))
    return results


def write_annotation_sheet(
    samples_root: Path, episode_ids: list[str], out_path: Path, fields: dict[str, Any] | None = None
) -> int:
    """Writes a CSV with one row per episode to fill in and pass back to
    `read_annotation_sheet`. Cells start from `fields`, then from the
    episode's own defaults (task, operator). Returns the number of rows."""
    import csv

    from datahive.episode import episode_stats

    shared = {k: v for k, v in (fields or {}).items() if v is not None}
    rows = []
    for episode_id in episode_ids:
        paths = resolve_episode_paths(samples_root, episode_id)
        header = read_header(paths.h5)
        try:
            duration = episode_stats(paths.h5).get("duration_s")
        except Exception:
            duration = None
        values = {**_episode_defaults(samples_root, header), **shared}
        row = {
            "episode_id": episode_id, "session_id": header.session_id, "trial_id": header.trial_id,
            "duration_s": "" if duration is None else round(duration, 2),
        }
        row.update({col: "" if values.get(col) is None else values[col] for col in SHEET_FIELD_COLUMNS})
        rows.append(row)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=[*SHEET_CONTEXT_COLUMNS, *SHEET_FIELD_COLUMNS])
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def read_annotation_sheet(path: Path) -> dict[str, dict[str, Any]]:
    """{episode_id: fields} from a bulk-annotation CSV. Blank cells are left
    out (so shared values or episode defaults apply); rows with no
    episode_id are ignored. Only episode_id plus the columns present are
    needed, in any order."""
    import csv

    out: dict[str, dict[str, Any]] = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or "episode_id" not in reader.fieldnames:
            raise AnnotationError(f"{path}: the sheet needs an 'episode_id' column")
        unknown = set(reader.fieldnames) - set(SHEET_CONTEXT_COLUMNS) - set(SHEET_FIELD_COLUMNS) - {"completion_time_s"}
        if unknown:
            raise AnnotationError(f"{path}: unknown column(s) {', '.join(sorted(unknown))}")
        for line, row in enumerate(reader, start=2):
            episode_id = (row.get("episode_id") or "").strip()
            if not episode_id:
                continue
            if episode_id in out:
                raise AnnotationError(f"{path}:{line}: episode '{episode_id}' appears twice")
            fields: dict[str, Any] = {}
            for col in (*SHEET_FIELD_COLUMNS, "completion_time_s"):
                value = (row.get(col) or "").strip()
                if not value:
                    continue
                if col in _INT_FIELDS:
                    try:
                        fields[col] = int(value)
                    except ValueError:
                        raise AnnotationError(f"{path}:{line}: {col} must be a whole number, got '{value}'")
                elif col == "completion_time_s":
                    try:
                        fields[col] = float(value)
                        fields["completion_source"] = "timer"
                    except ValueError:
                        raise AnnotationError(f"{path}:{line}: completion_time_s must be a number, got '{value}'")
                else:
                    fields[col] = value
            out[episode_id] = fields
    return out
