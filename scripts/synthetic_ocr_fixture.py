"""Generated benign text for network-none OCR qualification only."""
import base64
import io

def synthetic_samples():
    from PIL import Image, ImageDraw, ImageFont
    for known in ("Test123", "1234", "ABCD", "HELLO"):
        sample = Image.new("RGB", (192, 64), "white")
        ImageDraw.Draw(sample).text((12, 8), known, font=ImageFont.load_default(size=38), fill="black")
        with io.BytesIO() as buf:
            sample.save(buf, format="PNG")
            yield known, base64.b64encode(buf.getvalue()).decode()
