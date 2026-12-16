"""Free, local-only recognition of bounded owned text verification images.

This module never contacts a verification service, accepts a network URL,
stores image bytes, logs a candidate answer, or handles interactive challenges.
It runs in the isolated candidate worker; no production admission is added.
"""
from __future__ import annotations

import base64
import io
import math
import re

MAX_IMAGE_BYTES = 96 * 1024
MAX_IMAGE_PIXELS = 512 * 256
# Conservative model-score heuristic, not a calibrated probability of correctness.
MIN_CHARACTER_SCORE = 0.95
OCR_TIMEOUT_SECONDS = 8


def probability_rows(prediction, distribution):
    """Normalize documented legacy and modular upstream probability schemas.

    The modular model returns a singleton batch axis in either position.
    Never accept multiple batches or an inconsistent reported text.
    """
    if not isinstance(distribution, dict):
        return None
    if "probability" in distribution and "charsets" in distribution:
        alphabet = list(distribution["charsets"])
        rows = list(distribution["probability"])
    elif {"text", "probabilities", "charset"} <= set(distribution):
        if distribution["text"] != prediction:
            return None
        alphabet = list(distribution["charset"])
        rows = list(distribution["probabilities"])
        if len(rows) == 1 and rows[0] and isinstance(rows[0][0], (list, tuple)):
            rows = list(rows[0])
        elif rows and all(len(row) == 1 and isinstance(row[0], (list, tuple)) for row in rows):
            rows = [row[0] for row in rows]
    else:
        return None
    return alphabet, rows


def confident_text(prediction, distribution):
    """Require the documented probability output to agree with ordinary OCR.

    Blank/repeated CTC positions may occur, so compare raw and collapsed
    decoding. An ambiguous output, unknown shape or weak winning character
    is deliberately routed to the existing manual flow.
    """
    if not isinstance(prediction, str) or not re.fullmatch(r"[A-Za-z0-9]{2,32}", prediction):
        return None
    try:
        normalized = probability_rows(prediction, distribution)
        if normalized is None:
            return None
        alphabet, rows = normalized
        if not 2 <= len(alphabet) <= 20000 or not 1 <= len(rows) <= 512:
            return None
        raw, collapsed = [], []
        previous = None
        for row in rows:
            values = [float(value) for value in row]
            if (len(values) != len(alphabet) or
                    any(not math.isfinite(value) or not 0 <= value <= 1 for value in values)
                    or not math.isclose(sum(values), 1.0, abs_tol=0.02)):
                return None
            winner = max(range(len(values)), key=values.__getitem__)
            char = alphabet[winner]
            if not isinstance(char, str):
                return None
            if char:
                if not re.fullmatch(r"[A-Za-z0-9]", char) or values[winner] < MIN_CHARACTER_SCORE:
                    return None
                raw.append(char)
                if winner != previous:
                    collapsed.append(char)
            previous = winner
        if prediction not in ("".join(raw), "".join(collapsed)):
            return None
        return prediction
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def recognize_local_text(encoded: str, mime: str) -> str | None:
    """Load the already-installed offline model on demand; fail to manual.

    No endpoint, API key, model download, or external provider is used.
    """
    try:
        if mime not in ("image/png", "image/jpeg") or not isinstance(encoded, str):
            return None
        if len(encoded) > ((MAX_IMAGE_BYTES + 2) // 3) * 4:
            return None
        data = base64.b64decode(encoded, validate=True)
        if not data or len(data) > MAX_IMAGE_BYTES:
            return None
        from PIL import Image
        with Image.open(io.BytesIO(data)) as image:
            if (image.format != {"image/png": "PNG", "image/jpeg": "JPEG"}[mime]
                    or getattr(image, "n_frames", 1) != 1
                    or min(image.size) < 8 or image.width * image.height > MAX_IMAGE_PIXELS
                    or max(image.size) > 1024):
                return None
            image.verify()
        # The hash-qualified candidate wheel bundles the model locally.
        # Imported only for a valid bounded image, never at worker startup.
        import ddddocr
        model = ddddocr.DdddOcr(show_ad=False)
        return confident_text(model.classification(data),
                              model.classification(data, probability=True))
    except Exception:
        # Keep image, predicted text, exception contents and credentials private.
        return None
