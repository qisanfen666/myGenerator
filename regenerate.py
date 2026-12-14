# -*- coding: utf-8 -*-
"""局部重生成：卡点 REGENERATE 时只重跑失败镜，记录改动（seed/提示词）→ M3 数据源。

设计约束（交接文档 §一）：失败只重跑单镜，绝不全片重跑。
改动策略按尝试轮次轮换，模拟真实"改 seed / 改提示词 / 改描述"的排障过程。
"""
import judge
from state import event, save


def regen_action(shot_id: str, attempt: int, fail_dims: list[str]) -> str:
    """第 attempt 次（≥2）重生成的改动描述：seed 偏移 + 针对失败维度的提示词补强。"""
    base = judge.REGEN_ACTIONS[(attempt - 2) % len(judge.REGEN_ACTIONS)]
    dims = "+".join(fail_dims) if fail_dims else "全维"
    return f"重跑#{attempt}（镜{shot_id}）：{base}；针对 {dims}"


def record_action(state: dict, shot_id: str, attempt: int, fail_dims: list[str]) -> str:
    """登记改动记录并落盘（进入 state.regen_actions，report 生成 M3 表）。"""
    action = regen_action(shot_id, attempt, fail_dims)
    state["shots"][shot_id]["regen_actions"].append({"attempt": attempt, "action": action})
    event(state, "REGENERATE", action)
    save(state)
    return action
