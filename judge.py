# -*- coding: utf-8 -*-
"""LLM-as-judge 卡点判定：五维 rubric 三态判定（PASS / REGENERATE / FAIL）。

三态语义（对齐交接文档 §6.2）：
- PASS       本卡点通过，进入下一卡点
- REGENERATE 存在可局部修复维度 → 只重跑本镜本阶段（改 seed/提示词）
- FAIL       结构性不可修复 → 该镜 FAILED，转踩坑故事，绝不全片重跑

维度口径：
- C1 ref / C2 首帧：角色（=变脸，M1）/ 场景 / 色调 / 构图
- C3 草稿：角色 / 场景 / 色调 / 运镜 / 动作（BGM 只记录不判定）
- C4 final：重点查高清后才可见的画质/细节问题（M5 final 侧数据）
"""

REGEN_ACTIONS = [
    "改 seed（偏移随机种子）+ 强化'保持角色面部与服装完全一致'",
    "微调运镜描述：镜头运动放缓，明确起止构图",
    "强调色调锚点：暖黄低饱和胶片感，去除偏色",
]

C2_DIMS = ["角色", "场景", "色调", "构图"]
C3_DIMS = ["角色", "场景", "色调", "运镜", "动作"]
C4_DIMS = ["角色", "场景", "色调", "画质细节"]

# mock 判定剧本（确定性，让流水线真实走通 REGENERATE 路径）：
MOCK_C2_FAILS = {"3": ["角色"], "4": ["角色"]}   # 首跑变脸 2/6（M1 验收上限内，重跑后残留 0）
MOCK_C3_FAILS = {"4": ["运镜"], "6": ["色调"]}   # 复杂镜首跑失败（M4 方向性数据）
MOCK_FINAL_PROBLEM = {"3": "高清后发现手部细节畸变，draft 阶段不可见"}  # M5 画质类


def rubric(dims: list[str], context: str) -> str:
    dims_desc = "、".join(dims)
    return f"""你是 AIGC 视频产线的质检 judge。对照参考信息判定该镜头产物。
背景：{context}
请逐维度检查：{dims_desc}。
判定规则：
- 所有维度 pass → verdict 为 "PASS"
- 存在 fail 但可通过重跑单镜修复（seed/提示词层面）→ verdict 为 "REGENERATE"，并给出每维 reason
- 结构性不可修复 → verdict 为 "FAIL"
只输出 JSON：{{"verdict":"PASS|REGENERATE|FAIL","dims":{{"维度":{{"verdict":"pass|fail","reason":"..."}}}},"problems":[{{"dim":"维度","desc":"问题描述"}}],"bgm_note":"若适用记录 BGM 情绪提示，否则留空"}}"""


# ---------------------------------------------------------------- mock 判定

def mock_verdict(stage: str, shot_id: str, attempt: int) -> dict:
    """确定性判定剧本：C2 镜3/4 首跑变脸、C3 镜4/6 首跑失败，第 2 次全部收敛。"""
    plan = {"C2": MOCK_C2_FAILS, "C3": MOCK_C3_FAILS}.get(stage, {})
    all_dims = {"C1": ["角色", "构图"], "C2": C2_DIMS}.get(stage, C3_DIMS)
    fail_dims = plan.get(shot_id, []) if attempt == 1 else []
    dims = {d: {"verdict": "fail" if d in fail_dims else "pass",
                "reason": f"第{attempt}次生成：{d}维度与锚点不一致" if d in fail_dims else "符合预期"}
            for d in all_dims}
    problems = [{"dim": d, "desc": f"{stage}第{attempt}次生成发现 {d} 维度不一致"} for d in fail_dims]
    verdict = "REGENERATE" if fail_dims else "PASS"
    return {"verdict": verdict, "dims": dims, "problems": problems, "bgm_note": "记录：见分镜表情绪列"}


def mock_final_result(shot_id: str) -> dict:
    """C4 mock：全部 PASS，镜3 附带画质细节问题（M5 final 侧数据）。"""
    dims = {d: {"verdict": "pass", "reason": "高清下符合预期"} for d in C4_DIMS}
    problems = [{"dim": "画质细节", "desc": MOCK_FINAL_PROBLEM[shot_id]}] if shot_id in MOCK_FINAL_PROBLEM else []
    return {"verdict": "PASS", "dims": dims, "problems": problems, "bgm_note": ""}


def parse(judge_result: dict) -> tuple[str, list[str], list[dict]]:
    """归一化 VLM/mock 输出 → (verdict, fail_dims, problems)。"""
    verdict = judge_result.get("verdict", "FAIL")
    fail_dims = [d for d, v in judge_result.get("dims", {}).items()
                 if str(v.get("verdict", "")).lower() == "fail"]
    return verdict, fail_dims, judge_result.get("problems", [])
