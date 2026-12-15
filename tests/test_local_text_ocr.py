"""No actual source verification images, accounts or network in these tests."""
import math
import pytest

from app.local_text_ocr import confident_text, recognize_local_text

ALPHABET = ["", "A", "B", "1"]

def row(index, score=.98):
    return [score if i == index else (1-score)/3 for i in range(4)]

def distribution(*rows):
    return {"charsets": ALPHABET, "probability": list(rows)}

def test_confident_text_requires_agreement_and_handles_ctc_blanks():
    assert confident_text("AB1", distribution(row(1), row(1), row(0), row(2), row(3))) == "AB1"
    assert confident_text("AA", distribution(row(1), row(0), row(1))) == "AA"

@pytest.mark.parametrize("predicted,probs", [
    ("AB", distribution(row(1, .7), row(2))),
    ("BA", distribution(row(1), row(2))),
    ("AB", distribution([0.0, math.nan, 0.0, 0.0], row(2))),
    ("AB", distribution([0, 1, 0], row(2))),
    ("AB", distribution([0, .98, .98, 0], row(2))),
    ("AB", {"charsets": ALPHABET, "probability": []}),
    ("AB", "unexpected custom model output"),
    ("A B", distribution(row(1), row(2))),
])
def test_uncertain_or_malformed_result_is_manual(predicted, probs):
    assert confident_text(predicted, probs) is None

def test_invalid_or_non_raster_input_declines_without_model():
    assert recognize_local_text("https://example.test/image.png", "image/png") is None
    assert recognize_local_text("invalid", "image/png") is None
    assert recognize_local_text("a" * 140000, "image/png") is None
    assert recognize_local_text("aGVsbG8=", "text/html") is None

def test_modular_probability_schema_and_singleton_batch_axes():
    for tensor in ([[row(1), row(2)]], [[row(1)], [row(2)]], [row(1), row(2)]):
        assert confident_text("AB", {"text": "AB", "charset": ALPHABET, "probabilities": tensor}) == "AB"
    assert confident_text("AB", {"text": "BA", "charset": ALPHABET, "probabilities": [row(1), row(2)]}) is None
    assert confident_text("AB", {"text": "AB", "charset": ALPHABET,
                             "probabilities": [[row(1), row(2)], [row(1), row(2)]]}) is None
