from __future__ import annotations

import io
import math
from typing import Any

from PIL import Image, ImageDraw


def passage_level(result: dict[str, Any], duration_ms: int) -> dict[str, Any]:
    bin_ms = result["bin_ms"]
    bins = result["bins"]
    weights = [min(bin_ms, duration_ms - index * bin_ms) for index in range(len(bins))]
    if any(weight <= 0 for weight in weights):
        raise RuntimeError("Gramophone returned level bins beyond the passage")
    return {
        "peak": max((item["peak"] for item in bins), default=None),
        "rms": round(math.sqrt(sum(item["rms"] ** 2 * weight for item, weight in zip(bins, weights))
                               / sum(weights)), 5) if bins else None,
        "bin_ms": bin_ms,
        "bins": bins,
    }


def render_comparison(passages: dict[str, Any], scale: dict[str, Any]) -> bytes:
    image = Image.new("RGB", (960, 375), "#141121")
    draw = ImageDraw.Draw(image)
    draw.text((25, 20), "GRAMOPHONE   /   A/B PASSAGE COMPARISON", fill="#ffffff")
    draw.text((25, 42), "Mono RMS / full scale  |  Relative time  |  Same axes for A and B", fill="#d5cde9")
    amplitude = scale["rms_max"]
    time_ms = scale["relative_time_max_ms"]
    for index, (slot, passage) in enumerate(passages.items()):
        color = ("#f8a6dd", "#8ee7d4")[index]
        left, top = 26 + 466 * index, 122
        x0, x1 = left + 53, left + 423
        y0, y1 = top, top + 159
        start, end = passage["start_ms"], passage["end_ms"]
        level = passage["level"]
        draw.text((left, 78), f"{slot}  /  {start / 1000:.3f}-{end / 1000:.3f} s into track", fill=color)
        for fraction in (0.0, 0.5, 1.0):
            y = y1 - round(fraction * (y1 - y0))
            draw.line((x0, y, x1, y), fill="#524967")
            draw.text((left, y - 5), f"{amplitude * fraction:.2f}", fill="#d5cde9")
        draw.text((x0, y1 + 8), "0 s", fill="#d5cde9")
        draw.text((x1, y1 + 8), f"{time_ms / 1000:g} s", anchor="ra", fill="#d5cde9")
        for bin_index, item in enumerate(level["bins"]):
            begin = bin_index * level["bin_ms"]
            finish = min(begin + level["bin_ms"], end - start)
            y = y1 - round(item["rms"] / amplitude * (y1 - y0))
            draw.line((x0 + round(begin / time_ms * (x1 - x0)), y,
                       x0 + round(finish / time_ms * (x1 - x0)), y), fill=color, width=2)
        rhythm = passage["rhythm"]
        stereo = passage["stereo"]
        rms = level["rms"]
        balance = None if stereo is None else stereo["balance"]
        rms_text = "unavailable" if rms is None else f"{rms:.5f}"
        attacks = "unavailable" if rhythm is None else f"{rhythm['attacks_per_second']:.2f} / s"
        stereo_text = "unavailable" if balance is None else f"{balance:+.3f}"
        draw.text((left, 320), f"RMS {rms_text}    Energy attacks {attacks}", fill=color)
        draw.text((left, 342), f"Stereo balance {stereo_text}", fill=color)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
