"""The Pydantic TCM models must mirror the strict JSON schema the TCM prompt is written against."""

import json
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import BaseModel, ValidationError

from app.schemas.compliance import TcmEvaluation, TcmMatrix, TcmRow, TcmStatus
from app.services import compliance
from tests.mocks.tcm import make_matrix

_SCHEMA_FILE = Path(compliance.__file__).with_name("tcm_matrix.schema.json")
SCHEMA = json.loads(_SCHEMA_FILE.read_text("utf-8"))["schema"]
ROW_SCHEMA = SCHEMA["properties"]["rows"]["items"]
EVAL_SCHEMA = ROW_SCHEMA["properties"]["evaluations"]["items"]


@pytest.mark.parametrize(
    ("model", "schema"),
    [(TcmMatrix, SCHEMA), (TcmRow, ROW_SCHEMA), (TcmEvaluation, EVAL_SCHEMA)],
)
def test_models_mirror_reference_schema(model: type[BaseModel], schema: dict[str, Any]) -> None:
    assert set(model.model_fields) == set(schema["properties"]) == set(schema["required"])
    assert schema["additionalProperties"] is False
    assert model.model_config.get("extra") == "forbid"
    assert all(f.is_required() for f in model.model_fields.values())


def test_status_enum_matches_reference_schema() -> None:
    assert list(get_args(TcmStatus)) == EVAL_SCHEMA["properties"]["status"]["enum"]


def test_extra_key_rejected() -> None:
    data = make_matrix().model_dump()
    data["rows"][0]["evaluations"][0]["basis"] = "Direct Match"
    with pytest.raises(ValidationError):
        TcmMatrix.model_validate(data)


@pytest.mark.parametrize("confidence", [-1, 101])
def test_confidence_out_of_range_rejected(confidence: int) -> None:
    data = make_matrix().model_dump()
    data["rows"][0]["evaluations"][0]["confidence"] = confidence
    with pytest.raises(ValidationError):
        TcmMatrix.model_validate(data)
