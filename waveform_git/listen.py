"""Bounded solo previews from local WAVs, or a reference tone for existing MIDI notes."""
from array import array
from contextlib import contextmanager
import math
import shutil
import struct
import subprocess
import sys
import wave

from .changes import clips
from .native import require, walk
from .resolution import media_file
from .workspace import dump, transfer

RATE = 44100
MAX_SECONDS = 15


def _number(v):
    require(type(v) in (float, int) and math.isfinite(v) and abs(v) < 1e9, "試聴できない数値です。")
    return v


def _tempo(shared):
    seq = next((c for c in shared["edit"]["children"] if c.get("type") == "TEMPOSEQUENCE"), {})
    tempos = [n["props"] for n in seq.get("children", []) if n["type"] == "TEMPO"]
    if len(tempos) != 1 or not 0 < _number(tempos[0]["bpm"]) <= 1000:
        return None
    return tempos[0]["bpm"]


def _note_time(clip, note, bpm):
    return clip["start"] - clip.get("offset", 0) + note.get("b", 0) * 60 / bpm


def suggest(variants):
    """Start a second before the earliest differing clip or note, on one timeline."""
    groups = [clips(track) if track else {} for shared, track in variants]
    changed, fallback = [], []
    for cid in set().union(*groups):
        nodes = [g.get(cid) for g in groups]
        values = [n["props"].get("start", 0) for n in nodes if n]
        fallback.extend(values)
        if all(node == nodes[0] for node in nodes):
            continue
        bpm = _tempo(variants[0][0])
        if (bpm and all(n and n["type"] == "MIDICLIP" and n["props"] == nodes[0]["props"]
                        for n in nodes)):
            notes = [{dump(v["props"]): v["props"] for v in walk(n) if v["type"] == "NOTE"} for n in nodes]
            diff = set().union(*notes) - set.intersection(*(set(seq) for seq in notes))
            times = [_note_time(nodes[0]["props"], note, bpm) for seq in notes
                     for key, note in seq.items() if key in diff]
            if times:
                changed.extend(times)
                continue
        changed.extend(values)
    return round(max(0, min(changed or fallback or [0]) - 1), 3)


@contextmanager
def _wav(path):
    """Read only the requested slice. Also accept Waveform's stereo IEEE float WAVs."""
    with path.open("rb") as f:
        head = f.read(12)
        require(head[:4] == b"RIFF" and head[8:] == b"WAVE", "試聴は RIFF WAV に対応しています。")
        fmt, data = None, None
        for _ in range(1024):
            chunk = f.read(8)
            if len(chunk) < 8:
                break
            tag, size = struct.unpack("<4sI", chunk)
            pos = f.tell()
            if tag == b"fmt ":
                fmt = f.read(min(40, size))
            elif tag == b"data":
                data = pos, size
            if fmt and data:
                break
            f.seek(pos + size + (size & 1))
        require(fmt and len(fmt) >= 16 and data, "WAV のヘッダーを確認してください。")
        code, channels, rate, _, stride, bits = struct.unpack_from("<HHIIHH", fmt)
        if code == 65534 and len(fmt) == 40:
            code = struct.unpack_from("<H", fmt, 24)[0]
        require(channels in (1, 2) and 8000 <= rate <= 192000 and stride == channels * (bits // 8)
                and ((code == 1 and bits in (8, 16, 24, 32)) or (code == 3 and bits in (32, 64))),
                "試聴はモノラルまたはステレオの PCM / float WAV に対応しています。")
        require(data[0] + data[1] <= path.stat().st_size and data[1] % stride == 0,
                "WAV データが途中で切れています。")
        yield f, data[0], data[1] // stride, code, channels, rate, bits


def _samples(raw, code, bits):
    if bits == 24:
        # Sign-extend little-endian 24-bit PCM by shifting it up to 32 bits.
        packed = bytearray(len(raw) // 3 * 4)
        for j in range(3):
            packed[j + 1::4] = raw[j::3]
        raw, bits = packed, 32
    kind = ("f" if bits == 32 else "d") if code == 3 else {8: "B", 16: "h", 32: "i"}[bits]
    src = array(kind)
    src.frombytes(raw)
    if sys.byteorder != "little":
        src.byteswap()
    if bits == 8:
        return array("f", ((n - 128) / 128 for n in src))
    if code == 3:
        require(all(math.isfinite(n) for n in src), "WAV に非数値が含まれています。")
        return src
    scale = 1.0 / (1 << (bits - 1))
    return array("f", (n * scale for n in src))


def _audio(out, path, p, begin, end, relative):
    speed = _number(p.get("speed", 1))
    require(0.1 <= speed <= 4 and not p.get("reverse") and not p.get("reversed"),
            "逆再生または特殊な速度は Waveform で確認してください。")
    offset = _number(p.get("offset", 0))
    with _wav(path) as (f, pos, frames, code, channels, rate, bits):
        step = speed * rate / RATE
        source = offset * rate + (begin - relative) * step
        first = max(0, math.floor(source))
        last = min(frames, math.ceil(source + (end - begin) * step) + 1)
        if last <= first:
            return
        stride = channels * (bits // 8)
        require((last - first) * stride <= 64 * 1024 * 1024, "試聴区間を短くしてください。")
        f.seek(pos + first * stride)
        src = _samples(f.read((last - first) * stride), code, bits)
    pan = max(-1.0, min(1.0, _number(p.get("pan", 0))))
    left, right = min(1, 1 - pan), min(1, 1 + pan)
    for i in range(begin, end):
        x = source - first + (i - begin) * step
        if not 0 <= x < last - first:
            continue
        j = int(x)
        part = x - j
        a = j * channels
        b = min(j + 1, last - first - 1) * channels
        out[2*i] += left * (src[a] + part * (src[b] - src[a]))
        a += channels - 1
        b += channels - 1
        out[2*i+1] += right * (src[a] + part * (src[b] - src[a]))


def _midi(out, clip, bpm, start, begin, end, budget):
    require(bpm, "テンポが変化する MIDI は Waveform で確認してください。")
    p = clip["props"]
    require(p.get("speed", 1) == 1, "速度変更した MIDI は Waveform で確認してください。")
    for child in walk(clip):
        if child["type"] != "NOTE":
            continue
        n = child["props"]
        pitch, velocity = _number(n["p"]), _number(n["v"])
        require(0 <= pitch <= 127 and 0 <= velocity <= 127, "MIDI ノートが範囲外です。")
        onset = round((_note_time(p, n, bpm) - start) * RATE)
        length = round(_number(n["l"]) * 60 / bpm * RATE)
        low, high = max(onset, begin), min(end, onset + length)
        if high <= low:
            continue
        budget -= high - low
        require(budget >= 0, "同時発音が多いため試聴区間を短くしてください。")
        step = math.tau * 440 * 2 ** ((pitch - 69) / 12) / RATE
        level = velocity / 127 * 0.16
        for i in range(low, high):
            elapsed = i - onset
            gain = min(1, elapsed / 100, (length - elapsed) / 220)
            sample = level * gain * math.sin(step * elapsed)
            out[i*2] += sample
            out[i*2+1] += sample
    return budget


def render_preview(root, shared, track, start, seconds, dest, sources=None, bounce=None):
    """Write a fixed-gain stereo preview, never a Waveform mix or a Git object."""
    require(0 <= _number(start) < 86400 and 0 < _number(seconds) <= MAX_SECONDS, "試聴区間を確認してください。")
    frames = round(seconds * RATE)
    require(frames > 0, "試聴区間が短すぎます。")
    out = array("d", [0.0]) * (frames * 2)
    budget, checked = 16 * frames, {}
    if bounce is not None:
        require(bounce.is_file() and bounce.suffix.lower() == ".wav", "指定した WAV がありません。")
        _audio(out, bounce, {}, 0, frames, -round(start * RATE))
        track = None
    for clip in clips(track).values() if track else ():
        p = clip["props"]
        if p.get("disabled") or p.get("mute") or p.get("muted"):
            continue
        relative = round((_number(p.get("start", 0)) - start) * RATE)
        begin = max(0, relative)
        end = min(frames, relative + round(_number(p["length"]) * RATE))
        if begin >= end:
            continue
        if clip["type"] == "MIDICLIP":
            budget = _midi(out, clip, _tempo(shared), start, begin, end, budget)
            continue
        budget -= end - begin
        require(budget >= 0, "重なるクリップが多いため試聴区間を短くしてください。")
        sha = p["source"]["sha256"]
        if sha not in checked:
            if sources and sha in sources:
                transfer(sources[sha], expected=sha)
                checked[sha] = sources[sha]
            else:
                checked[sha] = media_file(root, sha)
        _audio(out, checked[sha], p, begin, end, relative)
    pcm = array("h", (max(-32768, min(32767, round(x * 16384))) for x in out))
    audible = any(pcm)
    if sys.byteorder != "little":
        pcm.byteswap()
    with dest.open("xb") as f, wave.open(f, "wb") as w:
        w.setparams((2, 2, RATE, frames, "NONE", ""))
        w.writeframes(pcm.tobytes())
    return audible


class Player:
    def __init__(self):
        self.process = None
        self.active = False

    def stop(self):
        if self.active and sys.platform == "win32":
            import winsound
            winsound.PlaySound(None, 0)
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
            self.process.wait(timeout=3)
            self.process = None
        self.active = False

    def play(self, path):
        self.stop()
        if sys.platform == "win32":
            import winsound
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        elif sys.platform == "darwin":
            self.process = subprocess.Popen(["afplay", str(path)])
        else:
            require(shutil.which("ffplay"), "Linux の試聴には ffplay が必要です。")
            self.process = subprocess.Popen(["ffplay", "-nodisp", "-autoexit", "-loglevel", "error", str(path)])
        self.active = True
