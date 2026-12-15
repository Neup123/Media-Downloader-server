"""Offline local OCR dependency qualification on a generated benign text image."""
import io
import json
from importlib.metadata import version
import os
from pathlib import Path
import resource
import socket
import time

assert os.geteuid() == 10001
assert {name for _, name in socket.if_nameindex()} == {"lo"}
assert not any(line.split()[1] == "00000000"
               for line in Path("/proc/net/route").read_text().splitlines()[1:])
assert version("ddddocr") == "1.6.1"

start = time.monotonic()
import ddddocr
from PIL import Image, ImageDraw, ImageFont

EXPECTED_TEXT = "Test123"
image = Image.new("RGB", (192, 64), "white")
ImageDraw.Draw(image).text((12, 8), EXPECTED_TEXT, font=ImageFont.load_default(size=38), fill="black")
with io.BytesIO() as buf:
    image.save(buf, format="PNG")
    fixture = buf.getvalue()
model = ddddocr.DdddOcr(show_ad=False)
loaded = time.monotonic()
result = model.classification(fixture)
finished = time.monotonic()
print(json.dumps({
    "candidate_version": version("ddddocr"),
    "python": __import__("platform").python_version(),
    "model_load_seconds": round(loaded - start, 3),
    "inference_seconds": round(finished - loaded, 3),
    "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    "synthetic_text_exact_match": isinstance(result, str) and result == EXPECTED_TEXT,
    "external_challenge_tested": False,
    "production_integration_tested": False,
}, sort_keys=True), flush=True)
if not isinstance(result, str) or result != EXPECTED_TEXT:
    raise SystemExit("Offline OCR did not reproduce the known synthetic text")
print("DDDDOCR_OFFLINE_MODEL_INFERENCE=PASS", flush=True)
del model

# Exercise the exact worker confidence gate, still in a network-none process.
# These are benign generated strings, not external challenge images.
from local_text_ocr import recognize_local_text, probability_rows
from synthetic_ocr_fixture import synthetic_samples
accepted = []
for known, encoded in synthetic_samples():
    answer = recognize_local_text(encoded, "image/png")
    assert answer is None or answer == known, "Confidence gate accepted an incorrect synthetic text"
    if answer is not None:
        accepted.append(known)
    else:
        # Diagnostic evidence only for our generated benign text. Never
        # print an image, provider source, prediction or actual user data.
        import base64
        probe = ddddocr.DdddOcr(show_ad=False)
        raw = base64.b64decode(encoded)
        predicted = probe.classification(raw)
        distribution = probe.classification(raw, probability=True)
        normalized = probability_rows(predicted, distribution)
        diagnostic = {"prediction_exact": predicted == known,
                      "schema": sorted(distribution) if isinstance(distribution, dict) else type(distribution).__name__}
        if normalized:
            alphabet, rows = normalized
            try:
                winners = [(max(row), alphabet[row.index(max(row))]) for row in rows]
                nonblank = [score for score, char in winners if char]
                diagnostic.update(rows=len(rows), alphabet=len(alphabet),
                                  minimum_nonblank_score=round(min(nonblank), 6) if nonblank else None,
                                  min_row_sum=round(min(sum(row) for row in rows), 6),
                                  max_row_sum=round(max(sum(row) for row in rows), 6))
            except (TypeError, ValueError, IndexError):
                diagnostic["shape_unexpected"] = True
        print("SYNTHETIC_OCR_CONFIDENCE_DIAGNOSTIC", json.dumps(diagnostic, sort_keys=True), flush=True)
assert accepted, "No benign synthetic sample passed the conservative confidence gate"
assert recognize_local_text("invalid", "image/png") is None
print("DDDDOCR_LOCAL_CONFIDENCE_GATE=PASS", len(accepted), flush=True)
