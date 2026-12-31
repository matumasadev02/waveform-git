"""Command-line interface for Waveform 14 native Edit collaboration."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from . import history
from .changes import import_track
from .native import require
from .workspace import describe, pack, read_edit, split, verify


def parser():
    p = argparse.ArgumentParser(prog="waveform-git", description="Waveform 14 native Edit workspaces")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, text in (
        ("inspect", "list track IDs, names and clip counts"),
        ("split", "create a new song workspace and verify lossless restoration"),
        ("verify", "check the Edit, native IDs and all referenced audio hashes"),
        ("pack", "write a new Waveform Edit folder with local audio paths"),
        ("import", "preview one performance from a saved Edit, add --apply to update"),
        ("diff", "compare working tracks with a Git revision"),
        ("check-merge", "check two committed branches without changing the index"),
        ("merge", "stage a verified Git merge into HEAD, without committing"),
    ):
        cmd = sub.add_parser(name, help=text, description=text)
        cmd.add_argument("--json", action="store_true")
        if name != "inspect":
            cmd.add_argument("-C", "--workspace", type=Path, default=None, required=name == "split",
                             help="song folder (default: current directory)")
        if name in {"inspect", "split", "import"}:
            cmd.add_argument("edit", type=Path)
        if name in {"split", "import"}:
            cmd.add_argument("--media-root", type=Path, help="trusted audio root (default: Edit folder)")
        if name == "pack":
            cmd.add_argument("-o", "--output", type=Path, required=True, help="new output folder")
            cmd.add_argument("--original-paths", action="store_true", help="byte check on the original machine")
        if name == "import":
            cmd.add_argument("--base", type=Path, required=True, help="base.json from pack")
            cmd.add_argument("--track", required=True, help="t + native track ID, e.g. t1032")
            cmd.add_argument("--apply", action="store_true")
            cmd.add_argument("--include-settings", action="store_true", help="include track effects and mix")
            cmd.add_argument("--allow-empty", action="store_true", help="approve erasing performance")
        if name == "diff":
            cmd.add_argument("ref", nargs="?", default="HEAD")
        if name == "check-merge":
            cmd.add_argument("left")
        if name in {"check-merge", "merge"}:
            cmd.add_argument("right")
    return p


def run(args):
    if args.cmd == "inspect":
        return describe(read_edit(args.edit))
    root = (args.workspace or Path.cwd()).absolute()
    if args.cmd == "split":
        return split(args.edit, root, args.media_root)
    if args.cmd == "diff":
        return history.diff(root, args.ref)
    if args.cmd == "check-merge":
        return history.preflight(root, args.left, args.right)[0]
    if args.cmd == "merge":
        return history.merge(root, args.right)
    if (root / ".git").exists():
        require(not history.git(root, "ls-files", "-u"), "Resolve Git conflicts first")
    if args.cmd == "pack":
        return pack(root, args.output, args.original_paths)
    if args.cmd == "verify":
        return verify(root)
    return import_track(root, args.edit, args.track, args.base, args.media_root, apply=args.apply,
                        include_settings=args.include_settings, allow_empty=args.allow_empty)


def display(result):
    if isinstance(result.get("tracks"), list):
        print(f"{result['version']}   {len(result['tracks'])} トラック   "
              f"音声 {result['audio']}  MIDI {result['midi']}  ノート {result['notes']}")
        for t in result["tracks"]:
            print(f"  {t['key']:>8}  {t['name']}   音声 {t['audio']}  ノート {t['notes']}")
            if t.get("midi_check"):
                print("            MIDI音源を確認してください。既定の音声出力に対し音源プラグインが見当たりません。")
        if "objects" in result:
            print(f"検証済み素材 {result['objects']} 件")
        if "roundtrip" in result:
            print("原本のバイト一致を確認しました。", result["roundtrip"])
    elif "state" in result:
        for side in ("left", "right"):
            print(side, result[side + "_commit"][:10], ", ".join(result[side]["tracks"]) or "変更なし",
                  "共有設定変更" if result[side]["shared"] else "")
        for reason in result["conflicts"]:
            print("競合", reason)
        print({"ready": "統合可能。素材の実体は統合時に検証します。",
               "blocked": "統合を保留しました。", "up_to_date": "取り込み済みです。",
               "staged": "検証済み。git commit で確定、git merge --abort で取り消せます。"}[result["state"]])
    elif "edit" in result:
        print(result["edit"])
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if "applied" in result:
            print("反映しました。" if result["applied"] else "未反映です。")


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = run(args)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            display(result)
        return int(result.get("state") == "blocked")
    except (OSError, ValueError, OverflowError, KeyError, TypeError, RecursionError,
            AttributeError, subprocess.SubprocessError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"waveform-git: {exc}", file=sys.stderr)
        return 2
