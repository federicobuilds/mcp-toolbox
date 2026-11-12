"""JSON Resume schema validation."""

import json
import os
from typing import Any

import jsonschema


_SCHEMA_PATH = os.path.join(os.path.dirname(__file__), "schema", "json_resume.json")
_schema_cache: dict | None = None


def _load_schema() -> dict:
    global _schema_cache
    if _schema_cache is None:
        with open(_SCHEMA_PATH, "r", encoding="utf-8") as f:
            _schema_cache = json.load(f)
    return _schema_cache


def validate_resume(data: Any) -> dict:
    """Validate a JSON Resume object.

    Returns:
        dict with:
            - valid: bool
            - errors: list of error message strings
            - warnings: list of warning strings
    """
    errors = []
    warnings = []

    if not isinstance(data, dict):
        return {"valid": False, "errors": ["Resume data must be a JSON object"], "warnings": []}

    schema = _load_schema()

    validator = jsonschema.Draft7Validator(schema)
    raw_errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))

    for err in raw_errors:
        path = ".".join(str(p) for p in err.absolute_path) if err.absolute_path else "(root)"
        # Treat additionalProperties as warnings, not errors
        if err.validator == "additionalProperties":
            warnings.append(f"Unknown field at {path}: {err.message}")
        else:
            errors.append(f"{path}: {err.message}")

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
    }
