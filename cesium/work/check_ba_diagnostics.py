"""Small standard-library checks and report regeneration; no geometry imports."""
import ast
import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
script = ROOT / "tools" / "ba_diagnostics.py"
ast.parse(script.read_text(encoding="utf-8"), filename=str(script))
spec = importlib.util.spec_from_file_location("ba_diagnostics_check", script)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
rows = [
    {"id": "true", "ba": {"ok": True, "current_adjusted": True}},
    {"id": "false", "ba": {"ok": True, "current_adjusted": False}},
    {"id": "missing", "ba": {"ok": True}},
    {"id": "invalid", "ba": {"ok": True, "current_adjusted": "yes"}},
    {"id": "rejected", "ba": {"ok": False, "current_adjusted": False, "reason": "too_few_points"}},
]
with patch.object(tool, "load_manifest", return_value={"session": "fixture", "items": rows}), \
        patch.object(tool, "strict_json", return_value={"config": {}, "ground_model": {}}):
    result = tool.summarize("fixture")
assert result["ba"]["accepted_windows"] == 4
assert result["ba"]["current_frame_adjusted"] == 1
assert result["ba"]["accepted_without_current_frame"] == 1
assert result["ba"]["accepted_current_frame_unknown"] == 2
assert result["ba"]["cohorts"]["ok_current_adjusted_unknown"]["records"] == 2
json.dumps(result, allow_nan=False)
print("AST and missing-current_adjusted fixture OK")


def old_fields(value):
    value = copy.deepcopy(value)
    value.pop("generated_at_utc", None)
    value.pop("interpretation", None)
    value["ba"].pop("accepted_current_frame_unknown", None)
    value["ba"]["cohorts"].pop("ok_current_adjusted_unknown", None)
    return value


for session, filename in (
    ("ba674_20261114", "ba674_initial_diagnostics.json"),
    ("ba674_queuefix_20261114", "ba674_queuefix_diagnostics.json"),
):
    output = ROOT / "docs" / filename
    old = json.loads(output.read_text(encoding="utf-8"))
    candidate = tool.summarize(session)
    assert candidate["ba"]["accepted_current_frame_unknown"] == 0
    assert old_fields(old) == old_fields(candidate), "existing observed metrics changed: " + session
    with contextlib.redirect_stdout(io.StringIO()):
        code = tool.main(["--session", session, "--output", str(output)])
    assert code == 0
    regenerated = json.loads(output.read_text(encoding="utf-8"))
    assert old_fields(old) == old_fields(regenerated)
    json.dumps(regenerated, allow_nan=False)
    print(session + ": regenerated; all previously stored measurements unchanged; unknown=0")
