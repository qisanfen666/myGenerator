# -*- coding: utf-8 -*-
"""镜头状态机 + state.json 持久化。

状态流转：PENDING → FIRST_FRAME → DRAFT → REGENERATE → FINAL → DONE / FAILED
- REGENERATE 只在卡点判定 REGENERATE 时进入，重生成后回到本阶段再判
- FAILED 表示该镜重跑次数耗尽仍未过 → 转踩坑故事，后续卡点跳过该镜（不全片重跑）
"""
import json
import os
from datetime import datetime
from pathlib import Path

ROOT = os.path.dirname(os.path.abspath(__file__))
ASSETS = Path(os.path.join(ROOT, "assets"))
STATE_PATH = ASSETS / "state.json"

# 合法状态集合（镜头状态机的节点）
STATES = ["PENDING", "FIRST_FRAME", "DRAFT", "REGENERATE", "FINAL", "DONE", "FAILED"]


def now() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _new_shot(meta: dict) -> dict:
    return {
        "meta": {k: meta[k] for k in ("shot_size", "camera", "complexity", "bgm")},
        "status": "PENDING",
        "attempts": {"first_frame": 0, "draft": 0, "final": 0},
        "first_frame": {"path": None, "judges": [], "passed_attempt": None},
        "draft": {"paths": [], "judges": [], "passed_attempt": None, "video_urls": {}},
        "final": {"path": None, "judge": None},
        "regen_actions": [],  # 每次重生成的改动记录（M3 重跑收敛数据源）
    }


def reset(bible: dict) -> dict:
    """从冻结的 shots.json 初始化全新 state（C0 资产锚点载入）。"""
    os.makedirs(ASSETS, exist_ok=True)
    state = {
        "frozen": {"bible": "01-剧本与世界Bible.md", "frozen_at": bible["_meta"]["frozen_at"]},
        "mode": "mock",
        "full_rebuild": False,  # 全片重跑硬性指标：流水线按设计永不触发
        "ref": {"status": "PENDING", "attempts": 0, "path": None, "judges": []},
        "shots": {s["id"]: _new_shot(s) for s in bible["shots"]},
        "problems": [],  # M5 问题登记：{shot, dim, desc, stage}
        "ledger": [],    # 成本账本：每笔生成/判定一条（M2 数据源）
        "events": [{"t": now(), "node": "C0", "msg": "冻结 Bible 载入，state 初始化"}],
    }
    save(state)
    return state


def save(state: dict) -> None:
    os.makedirs(ASSETS, exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def load() -> dict:
    if not os.path.exists(STATE_PATH):
        raise FileNotFoundError("assets/state.json 不存在，请先运行 pipeline.py 初始化")
    with open(STATE_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def exists() -> bool:
    return os.path.exists(STATE_PATH)


def event(state: dict, node: str, msg: str) -> None:
    state["events"].append({"t": now(), "node": node, "msg": msg})
    print(f"[{now()}] [{node}] {msg}")


def problem(state: dict, shot: str, dim: str, desc: str, stage: str) -> None:
    """M5 问题登记：按维度分类记录，供 draft 查全率统计。"""
    state["problems"].append({"shot": shot, "dim": dim, "desc": desc, "stage": stage})
    save(state)


def set_status(state: dict, shot_id: str, status: str) -> None:
    if status not in STATES:
        raise ValueError(f"非法状态：{status}")
    state["shots"][shot_id]["status"] = status
    save(state)


def passed_ids(state: dict, stage_status: str) -> list:
    """该卡点已通过（可进入下一卡点）的镜号列表。"""
    order = ["PENDING", "FIRST_FRAME", "DRAFT", "FINAL", "DONE"]
    return [sid for sid, s in state["shots"].items()
            if order.index(s["status"]) >= order.index(stage_status)]
