"""Dry-run a short, blind audio-input check. Only --send contacts the API."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import os
import struct
import wave


RATE = 24000
DURATION_SECONDS = 10
PROMPT = (
    "Which pitch order repeats in the attached audio? Reply LOW_HIGH if the lower tone is first, "
    "HIGH_LOW if the higher tone is first, or UNKNOWN if no audio is available or you cannot tell."
)


def make_wav(first: int, second: int) -> bytes:
    data = bytearray(DURATION_SECONDS * RATE * 2)
    length = RATE // 4
    for pair_start in (1, 4, 7):
        for start, hz in ((pair_start, first), (pair_start + 1, second)):
            for sample in range(length):
                fade = min(1, sample / 240, (length - 1 - sample) / 240)
                value = round(12000 * fade * math.sin(math.tau * hz * sample / RATE))
                struct.pack_into("<h", data, 2 * (start * RATE + sample), value)
    output = io.BytesIO()
    with wave.open(output, "wb") as recording:
        recording.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        recording.writeframes(data)
    return output.getvalue()


def message(wav: bytes | None) -> dict:
    parts = [{"type": "text", "text": PROMPT}]
    if wav is not None:
        parts.append({"type": "input_audio", "input_audio": {
            "format": "wav", "data": base64.b64encode(wav).decode("ascii"),
        }})
    return {"role": "user", "content": parts}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send", action="store_true", help="Send the generated clips and text-only control.")
    parser.add_argument("--model", default="gpt-audio-1.5")
    args = parser.parse_args()
    cases = [("LOW_HIGH", make_wav(280, 880)), ("HIGH_LOW", make_wav(880, 280)), ("UNKNOWN", None)]
    report = {"model": args.model, "sent": args.send, "cases": []}
    client = None
    if args.send:
        if not os.environ.get("OPENAI_API_KEY"):
            parser.error("--send requires OPENAI_API_KEY in the environment")
        from openai import OpenAI

        client = OpenAI(base_url="https://api.openai.com/v1", max_retries=0)

    for expected, signal in cases:
        request = message(signal)
        result = {"expected": expected}
        if signal is not None:
            encoded = request["content"][1]["input_audio"]["data"]
            wav = base64.b64decode(encoded, validate=True)
            with wave.open(io.BytesIO(wav), "rb") as audio:
                result["duration_seconds"] = audio.getnframes() / audio.getframerate()
            result["sha256"] = hashlib.sha256(wav).hexdigest()
        if client is not None:
            response = client.chat.completions.create(
                model=args.model, store=False, modalities=["text"], messages=[request],
                max_completion_tokens=64,
            )
            answer = (response.choices[0].message.content or "").strip().upper()
            result.update(observed=answer, passed=answer == expected)
        report["cases"].append(result)

    print(json.dumps(report, indent=2))
    return int(client is not None and not all(case["passed"] for case in report["cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
