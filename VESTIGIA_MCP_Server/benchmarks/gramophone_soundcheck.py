"""Score deterministic decoded-PCM fixtures against known source values."""
from __future__ import annotations

import json
import math
import struct
from typing import Any

from vestigia_mcp.gramophone_pitch import measure_pitch
from vestigia_mcp.gramophone_rhythm import measure_pocket, measure_rhythm
from vestigia_mcp.gramophone_stereo import measure_stereo


def click_track(duration_ms: int, onsets_ms: list[int]) -> bytes:
    pcm = bytearray(duration_ms * 8 * 2)
    click = struct.pack("<200h", *(round(18000 * math.sin(math.tau * 800 * i / 8000))
                                   for i in range(200)))
    for onset in onsets_ms:
        start = onset * 8 * 2
        pcm[start:start + len(click)] = click
    return bytes(pcm)


def tone(frequency: float, rate: int, samples: int, phase: float = 0.0) -> list[int]:
    return [round(16000 * math.sin(math.tau * frequency * i / rate + phase))
            for i in range(samples)]


def timing_checks() -> list[dict[str, Any]]:
    start_ms = 20000
    duration_ms = 12000
    bpm = 140
    expected_ms = [160 + round(i * 60000 / bpm) for i in range(28)]
    rhythm = measure_rhythm(click_track(duration_ms, expected_ms), start_ms, start_ms + duration_ms)
    actual_ms = [attack["time_ms"] - start_ms for attack in rhythm["attacks"]]
    error_ms = (max(abs(actual - expected) for actual, expected in zip(actual_ms, expected_ms))
                if len(actual_ms) == len(expected_ms) else None)
    candidates = [candidate["bpm"] for candidate in rhythm["tempo_candidates"]]
    offsets_ms = [-27, 33, -34, 25]
    grid_times = [160 + 500 * i for i in range(len(offsets_ms))]
    shifted_ms = [grid + offset for grid, offset in zip(grid_times, offsets_ms)]
    pocket = measure_pocket(click_track(2400, shifted_ms), start_ms, 120, start_ms + 160, 1)
    actual_offsets = [attack["offset_ms"] for attack in pocket["attacks"]]
    return [
        {"check": "attack timing", "expected_attacks": len(expected_ms),
         "detected_attacks": len(actual_ms), "max_error_ms": error_ms, "tolerance_ms": 10,
         "passed": error_ms is not None and error_ms <= 10},
        {"check": "tempo candidates", "expected_bpm": bpm, "observed_bpm": candidates, "tolerance_bpm": 3,
         "passed": any(abs(candidate - bpm) <= 3 for candidate in candidates)},
        {"check": "signed timing against an explicit grid", "expected_ms": offsets_ms,
         "observed_ms": actual_offsets, "tolerance_ms": 10,
         "passed": len(actual_offsets) == len(offsets_ms) and all(
             actual * expected > 0 and abs(actual - expected) <= 10
             for actual, expected in zip(actual_offsets, offsets_ms))},
    ]


def stereo_checks() -> list[dict[str, Any]]:
    left = tone(330, 16000, 16000)
    sections = [
        ("left only", [0] * len(left), {"balance": -1.0, "correlation": None}),
        ("in phase", left, {"correlation": 1.0, "side_energy_fraction": 0.0}),
        ("opposite phase", [-sample for sample in left],
         {"correlation": -1.0, "mid_rms": 0.0, "side_energy_fraction": 1.0}),
    ]
    pcm = b"".join(struct.pack("<hh", left_sample, right_sample)
                   for _, right, _ in sections for left_sample, right_sample in zip(left, right))
    windows = measure_stereo(pcm, 2, 7000, 10000)["windows"]
    results = []
    for index, (label, _, expected) in enumerate(sections):
        expected = {"start_ms": 7000 + index * 1000, **expected}
        observed = {name: windows[index][name] for name in expected} if index < len(windows) else {}
        results.append({"check": f"stereo {label}", "expected": expected, "observed": observed,
                        "passed": observed == expected})
    return results


def pitch_checks() -> list[dict[str, Any]]:
    results = []
    for frequency in (54.5, 55.0, 220.0, 440.0, 1000.0, 1000.5):
        observations = []
        for phase in (0.0, 1.2):
            pcm = struct.pack("<3200h", *tone(frequency, 8000, 3200, phase))
            frames = measure_pitch(pcm, 3000, "caller_asserted_monophonic", 0, 20)["frames"]
            observations.extend(frame["candidate_hz"] for frame in frames)
        in_range = 55 <= frequency <= 1000
        measured = [candidate for candidate in observations if candidate is not None]
        tolerance_hz = max(0.05, frequency * 0.005)
        error_hz = round(max(abs(candidate - frequency) for candidate in measured), 3) if measured else None
        passed = len(observations) == 14
        if in_range:
            passed = passed and len(measured) == 14 and error_hz is not None and error_hz <= tolerance_hz
        else:
            passed = passed and not measured
        results.append({"check": "monophonic pitch", "fixture_hz": frequency, "in_range": in_range,
                        "frames": len(observations), "candidate_frames": len(measured), "max_error_hz": error_hz,
                        "tolerance_hz": tolerance_hz, "passed": passed})
    return results


def main() -> int:
    results = timing_checks() + stereo_checks() + pitch_checks()
    print(json.dumps(results, indent=2))
    return 0 if all(result["passed"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
