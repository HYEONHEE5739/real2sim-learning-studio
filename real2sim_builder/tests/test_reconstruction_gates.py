"""Literal Memo witness checks shared by Scene workspace submissions."""
import pytest

from real2sim_builder.authoring import memo_dimension_claims


@pytest.mark.parametrize(("width_unit", "value_text"), [("mm", "100"), ("cm", "10"), ("m", "0.1")])
def test_memo_numeric_witness_units_are_verified_before_measured(width_unit, value_text):
    text = f"컵 높이는 {value_text}{width_unit}야."
    witness = {"field": "z", "object_id": "cup", "subject_quote": "컵", "axis_quote": "높이",
               "statement_quote": text, "value_quote": value_text + width_unit, "value": value_text,
               "unit": width_unit}
    geometry = {"dimensions_m": [None, None, .1], "wall_m": None, "evidence_quote": text,
                "measurement_claims": [witness]}
    memo = {"text": text}
    cup = {"id": "cup", "prompt": "컵"}
    assert memo_dimension_claims(geometry, cup, memo, {})
    with pytest.raises(ValueError, match="numeric/unit conversion"):
        memo_dimension_claims({**geometry, "dimensions_m": [None, None, .2]}, cup, memo, {})
    assert not memo_dimension_claims({**geometry, "measurement_claims": []}, cup, memo, {})
