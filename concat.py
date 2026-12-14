# -*- coding: utf-8 -*-
"""ffmpeg 拼接：通过卡点的 final 片段按镜号顺序拼成成片。

ffmpeg 缺失或 mock 占位文件时优雅降级：跳过拼接并给出安装提示，不影响验收数据产出。
"""
import os
import shutil
import subprocess

ROOT = os.path.dirname(os.path.abspath(__file__))
OUTPUT = os.path.join(ROOT, "assets", "final_output.mp4")


def _ffmpeg_cmd() -> str | None:
    """ffmpeg 可执行文件：优先 FFMPEG_PATH，其次 ~/.cache/ffmpeg/、~/.local/bin/，最后 PATH。"""
    explicit = os.getenv("FFMPEG_PATH")
    if explicit and os.path.isfile(explicit):
        return explicit
    home = os.path.expanduser("~")
    for cand in (os.path.join(home, ".cache", "ffmpeg", "ffmpeg.exe"),
                 os.path.join(home, ".local", "bin", "ffmpeg.exe")):
        if os.path.isfile(cand):
            return cand
    return shutil.which("ffmpeg")


def ffmpeg_available() -> bool:
    return _ffmpeg_cmd() is not None


def is_real_video(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(12).startswith(b"\x00\x00\x00")
    except OSError:
        return False


def concat(video_paths: list[str]) -> str | None:
    """按顺序拼接；返回成片路径，降级时返回 None 并说明原因。"""
    if not ffmpeg_available():
        print("[C5] 跳过拼接：未检测到 ffmpeg。安装后重跑 `python pipeline.py --concat-only`")
        return None
    real = [p for p in video_paths if is_real_video(os.path.join(ROOT, p))]
    if len(real) != len(video_paths):
        print(f"[C5] 跳过拼接：存在 mock 占位片段（{len(video_paths) - len(real)} 个）")
        return None
    list_path = os.path.join(ROOT, "assets", "concat_list.txt")
    with open(list_path, "w", encoding="utf-8") as f:
        for p in video_paths:
            f.write(f"file '{os.path.abspath(os.path.join(ROOT, p))}'\n")
    subprocess.run([_ffmpeg_cmd(), "-y", "-f", "concat", "-safe", "0", "-i", list_path,
                    "-c", "copy", OUTPUT], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return os.path.relpath(OUTPUT, ROOT)
