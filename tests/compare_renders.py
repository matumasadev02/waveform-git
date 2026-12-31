"""Measure 16-bit Waveform renders on the same sample grid. Requires NumPy."""
import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import wave

import numpy as np


def db(value):
    return round(20 * math.log10(value / 32768), 5) if value > 0 else None


def compare(left, right):
    with wave.open(str(left), "rb") as x, wave.open(str(right), "rb") as y:
        if x.getparams()[:4] != y.getparams()[:4] or x.getsampwidth() != 2 or not x.getnframes():
            raise ValueError("Expected matching non-empty PCM16 WAV renders")
        rate, channels, frames = x.getframerate(), x.getnchannels(), x.getnframes()
        hashes = [sha256(), sha256()]
        sums = np.zeros((3, channels))
        peaks = np.zeros((3, channels))
        diff_count = 0
        first, last = None, None
        for start in range(0, frames, rate):
            count = min(rate, frames - start)
            a, b = x.readframes(count), y.readframes(count)
            if len(a) != count * channels * 2 or len(b) != len(a):
                raise ValueError("Truncated WAV")
            hashes[0].update(a)
            hashes[1].update(b)
            aa, bb = (np.frombuffer(buf, "<i2").reshape(-1, channels).astype(np.float64)
                      for buf in (a, b))
            delta = aa - bb
            for idx, signal in enumerate((aa, bb, delta)):
                sums[idx] += (signal * signal).sum(axis=0)
                peaks[idx] = np.maximum(peaks[idx], np.abs(signal).max(axis=0))
            changed = np.flatnonzero(delta.any(axis=1))
            if changed.size:
                if first is None:
                    first = int(changed[0]) + start
                last = int(changed[-1]) + start
                diff_count += len(changed)
        metrics = [{"peak_dbfs": [db(z) for z in p], "rms_dbfs": [db(z) for z in np.sqrt(s / frames)]}
                   for p, s in zip(peaks, sums)]
        return {"rate": rate, "channels": channels, "frames": frames, "seconds": frames / rate,
                "pcm_sha256": [h.hexdigest() for h in hashes],
                "left": metrics[0], "right": metrics[1], "difference": metrics[2],
                "changed_frames": diff_count, "first_changed_frame": first, "last_changed_frame": last,
                "identical_pcm": diff_count == 0, "both_non_silent": bool((peaks[:2] > 0).all())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path)
    parser.add_argument("right", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.left, args.right), indent=2))
