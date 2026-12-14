# -*- coding: utf-8 -*-
"""验收报告：从 state.json 自动计算 M1-M6 六指标，按三分级判定（PASS/PASS-修正/FAIL→踩坑）。

判定口径见《AIGC视频产线-交接文档》§6.1-6.3。产出 assets/验收报告.md。
可独立运行：python report.py
"""
import json
import os
import sys
from datetime import datetime

import ledger

ROOT = os.path.dirname(os.path.abspath(__file__))
REPORT_PATH = os.path.join(ROOT, "assets", "验收报告.md")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


# ---------------------------------------------------------------- 指标计算

def m1_face_drift(state: dict) -> dict:
    """M1 变脸率：首跑角色维 fail 占比 + 重跑后残留占比。"""
    shots = state["shots"]
    total = len(shots)
    first_fail, residual = [], []
    for sid, s in shots.items():
        judges = s["first_frame"]["judges"]
        if not judges:
            continue
        if "角色" in judges[0]["fails"]:
            first_fail.append(sid)
        if "角色" in judges[-1]["fails"]:
            residual.append(sid)
    return {"first": f"{len(first_fail)}/{total}", "residual": f"{len(residual)}/{total}",
            "first_ids": first_fail, "residual_ids": residual}


def m3_regen(state: dict) -> dict:
    """M3 局部重跑收敛：draft 通过所用重跑次数 + 零全片重跑硬性检查。"""
    shots = state["shots"]
    rows, within2 = [], 0
    for sid, s in shots.items():
        pa = s["draft"]["passed_attempt"]
        if pa is not None:
            regen = pa - 1
            within2 += regen <= 2
            rows.append((sid, regen))
    total = len(shots)
    zero_full = not state.get("full_rebuild", True)
    ok = within2 >= max(1, round(total * 4 / 6)) and zero_full
    return {"rows": rows, "within2": within2, "total": total,
            "zero_full_rebuild": zero_full, "pass": ok}


def m4_complexity(state: dict) -> dict:
    """M4 复杂度方向性：首跑失败率 简单 vs 复杂（C2+C3 合并口径，另分列单卡点）。"""
    def rate(ids):
        stats = {"fail": 0, "total": 0}
        for sid in ids:
            s = state["shots"][sid]
            for stage in ("first_frame", "draft"):
                judges = s[stage]["judges"]
                if judges:
                    stats["total"] += 1
                    if judges[0]["verdict"] != "PASS":
                        stats["fail"] += 1
        return stats

    simple = [sid for sid, s in state["shots"].items() if s["meta"]["complexity"] == "简单"]
    complex_ = [sid for sid, s in state["shots"].items() if s["meta"]["complexity"] == "复杂"]
    rs, rc = rate(simple), rate(complex_)
    fs = rs["fail"] / rs["total"] if rs["total"] else 0
    fc = rc["fail"] / rc["total"] if rc["total"] else 0
    direction = fc > fs
    mult = f"{fc / fs:.1f}x" if fs > 0 and direction else ("∞" if direction and fs == 0 and fc > 0 else "1")
    return {"simple": f"{rs['fail']}/{rs['total']}", "complex": f"{rc['fail']}/{rc['total']}",
            "direction": direction, "multiplier": mult}


DIM_CLASS = {"角色": "一致性", "场景": "一致性", "色调": "一致性", "构图": "一致性",
             "运镜": "动作/运镜", "动作": "动作/运镜", "画质细节": "画质/细节"}


def m5_recall(state: dict) -> dict:
    """M5 draft 查全率：draft 侧 vs final 侧发现的问题数，按维度分类。"""
    draft_p = [p for p in state["problems"] if p["stage"] == "draft"]
    final_p = [p for p in state["problems"] if p["stage"] == "final"]
    total = len(draft_p) + len(final_p)
    recall = len(draft_p) / total if total else None
    by_class = {}
    for p in state["problems"]:
        c = DIM_CLASS.get(p["dim"], "其他")
        by_class.setdefault(c, {"draft": 0, "final": 0})
        by_class[c][p["stage"]] += 1
    return {"draft_n": len(draft_p), "final_n": len(final_p), "recall": recall,
            "by_class": by_class}


def m6_delivery(state: dict) -> dict:
    """M6 交付齐备度：五项清单核对。"""
    finals = [s["final"]["path"] for s in state["shots"].values() if s["final"]["path"]]
    film_ok = bool(state.get("final_output")) or (len(finals) == len(state["shots"]) and finals)
    items = {
        "成片（final 片段/拼接）": film_ok,
        "卡点记录表": any(s["first_frame"]["judges"] or s["draft"]["judges"]
                         for s in state["shots"].values()),
        "成本账本": len(state["ledger"]) > 0,
        "踩坑故事": bool(state["problems"]) or any(
            s["status"] == "FAILED" for s in state["shots"].values()),
        "修正方案": True,  # 本报告固定输出 §修正方案
    }
    return {k: ("齐备" if v else "缺") for k, v in items.items()}, all(items.values())


# ---------------------------------------------------------------- 三分级判定

def _verdict(ok: bool, direction_ok: bool = True) -> str:
    if ok:
        return "PASS"
    return "PASS-修正" if direction_ok else "FAIL→踩坑"


def build(state: dict) -> dict:
    m1, m3, m4, m5 = m1_face_drift(state), m3_regen(state), m4_complexity(state), m5_recall(state)
    cost = ledger.summary(state)
    m6_items, m6_ok = m6_delivery(state)

    # 验收值 v1.0：M1 首跑≤2/6 且残留≤1/6；M2 ≥1:4；M3 硬性零全片重跑 + ≥4/6 镜 ≤2 次
    m1_first_n = int(m1["first"].split("/")[0])
    m1_res_n = int(m1["residual"].split("/")[0])
    ratio = cost["m2_ratio"]

    m2_verdict = "待测（final 未实测）" if ratio is None else (
        "PASS" if ratio >= 4 else ("PASS-修正" if ratio >= 3 else "FAIL→踩坑"))
    results = {
        "M1": {"value": f"首跑 {m1['first']}，重跑后残留 {m1['residual']}",
               "target": "首跑 ≤2/6；重跑后 ≤1/6",
               "verdict": _verdict(m1_first_n <= 2 and m1_res_n <= 1)},
        "M2": {"value": f"1:{ratio}" if ratio else "未实测", "target": "≥1:4 确认制成立",
               "verdict": m2_verdict},
        "M3": {"value": f"{m3['within2']}/{m3['total']} 镜 ≤2 次重跑内通过；"
                        f"全片重跑={'0 次' if m3['zero_full_rebuild'] else '发生过（违规）'}",
               "target": "≥4/6 镜 ≤2 次过 + 零全片重跑（硬性）",
               "verdict": _verdict(m3["pass"], m3["zero_full_rebuild"])},
        "M4": {"value": f"简单 {m4['simple']} vs 复杂 {m4['complex']}（倍数 {m4['multiplier']}）",
               "target": "方向成立（复杂更易失败）+ 记录倍数",
               "verdict": _verdict(m4["direction"])},
        "M5": {"value": f"draft 侧 {m5['draft_n']} 个 / final 侧 {m5['final_n']} 个"
                        + (f"，查全率 {m5['recall']:.0%}" if m5["recall"] is not None else ""),
               "target": "记录型指标：按维度分类，无达标线",
               "verdict": "PASS（记录完成）"},
        "M6": {"value": "；".join(f"{k}:{v}" for k, v in m6_items.items()),
               "target": "五项全齐备", "verdict": _verdict(m6_ok)},
    }
    return {"m1": m1, "m3": m3, "m4": m4, "m5": m5, "m6": m6_items,
            "cost": cost, "results": results}


# ---------------------------------------------------------------- 报告渲染

def _pitfalls(state: dict, results: dict) -> list[str]:
    """踩坑故事自动起草：FAILED 镜 + FAIL/修正项。"""
    stories = []
    for sid, s in state["shots"].items():
        if s["status"] == "FAILED":
            last = (s["draft"]["judges"] or s["first_frame"]["judges"] or [{}])[-1]
            stories.append(f"镜{sid}：状态 FAILED，末次判定失败维度 {last.get('fails')}。"
                           f"重跑轨迹：{json.dumps(s['regen_actions'], ensure_ascii=False) or '无'}")
    if results["results"]["M2"]["verdict"].startswith(("PASS-", "FAIL")):
        stories.append(f"M2 实测 {results['results']['M2']['value']}：纸面 1:10 的假设需按实测修正叙事")
    if not stories:
        stories.append("本轮无 FAILED 镜与 FAIL 指标；踩坑记录见问题登记表（draft 查不出的项）")
    return stories


def _fixups(state: dict, results: dict) -> list[str]:
    """修正方案自动起草：由三分级结果驱动。"""
    fix = [
        "五维并列 → 四维锚定（角色/场景/色调/运镜）+ BGM 改为情绪映射（只记录不判定）——已在 v1 落实",
        "draft 确认只看一致性与动作，画质/细节放 final 检（M5 实测数据佐证）",
    ]
    r = results["results"]
    if r["M2"]["verdict"] == "PASS-修正":
        fix.append(f"M2 实测 {r['M2']['value']}：确认制仍成立（final 重跑一次的浪费 ≫ draft 确认成本），纸面 1:10 改按实测")
    if not results["m4"]["direction"]:
        fix.append("M4 方向不成立：复杂度分流路由需重审（简单/复杂标注口径或档位策略修正）")
    if int(results["m1"]["residual"].split("/")[0]) > 0:
        fix.append("M1 重跑后仍有变脸残留：ref 锚点机制需补强（多 ref 角卡/换模型档位）")
    return fix


def render(state: dict, data: dict) -> str:
    r = data["results"]
    mode_label = "模拟数据（mock）" if state["mode"] == "mock" else "真实计费（Ark API）"
    lines = [
        "# AIGC 视频产线 · 自动验收报告",
        "",
        f"> 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}｜模式：{mode_label}"
        f"｜口径：{len(state['shots'])} 镜｜判定依据：交接文档 §6.1 验收值 v1.0",
        "",
        "## 一、六指标总表",
        "",
        "| # | 指标 | 实测值 | 验收值 v1.0 | 判定 |",
        "|---|---|---|---|---|",
    ]
    names = {"M1": "变脸率", "M2": "draft:final 成本比", "M3": "局部重跑收敛",
             "M4": "复杂度失败率差", "M5": "draft 查全率", "M6": "交付齐备度"}
    for k in ("M1", "M2", "M3", "M4", "M5", "M6"):
        lines.append(f"| {k} | {names[k]} | {r[k]['value']} | {r[k]['target']} | **{r[k]['verdict']}** |")

    lines += ["", "## 二、卡点记录表（C2 首帧 / C3 草稿）", "",
              "| 镜号 | 复杂度 | 首帧过(第n次) | 首帧失败维 | draft过(第n次) | draft失败维 | 最终状态 |",
              "|---|---|---|---|---|---|---|"]
    for sid, s in sorted(state["shots"].items()):
        ff, dr = s["first_frame"], s["draft"]
        ff_fails = "；".join(j["fails"][0] if j["fails"] else "-" for j in ff["judges"]) or "-"
        dr_fails = "；".join(j["fails"][0] if j["fails"] else "-" for j in dr["judges"]) or "-"
        lines.append(f"| {sid} | {s['meta']['complexity']} | "
                     f"{ff['passed_attempt'] or '未过'} | {ff_fails} | "
                     f"{dr['passed_attempt'] or '未过'} | {dr_fails} | {s['status']} |")

    lines += ["", "## 三、重生成实验记录表（M3 数据源）", "",
              "| 镜号 | 重跑# | 改动（seed/提示词） |", "|---|---|---|"]
    for sid, s in sorted(state["shots"].items()):
        for a in s["regen_actions"]:
            lines.append(f"| {sid} | {a['attempt']} | {a['action']} |")
    if not any(s["regen_actions"] for s in state["shots"].values()):
        lines.append("| - | - | 本轮无重生成 |")

    lines += ["", "## 四、问题登记表（M5 数据源）", "",
              "| 镜号 | 维度 | 分类 | 问题描述 | 发现阶段 |", "|---|---|---|---|---|"]
    for p in state["problems"]:
        lines.append(f"| {p['shot']} | {p['dim']} | {DIM_CLASS.get(p['dim'], '其他')} "
                     f"| {p['desc']} | {p['stage']} |")
    if not state["problems"]:
        lines.append("| - | - | - | 本轮无登记问题 | - |")

    lines += ["", "## 五、成本账本（M2 数据源）", "", ledger.markdown(state)]

    lines += ["", "## 六、BGM 情绪映射（只记录不判定）", "",
              "| 镜号 | 情绪/音乐提示 |", "|---|---|"]
    for sid, s in sorted(state["shots"].items()):
        lines.append(f"| {sid} | {s['meta']['bgm']} |")

    lines += ["", "## 七、踩坑记录（自动起草）", ""]
    lines += [f"- {s}" for s in _pitfalls(state, data)]

    lines += ["", "## 八、修正方案（实践修正纸面方案）", ""]
    lines += [f"- {s}" for s in _fixups(state, data)]
    lines.append("")
    return "\n".join(lines)


def generate(state: dict) -> str:
    data = build(state)
    os.makedirs(os.path.dirname(REPORT_PATH), exist_ok=True)
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write(render(state, data))
    return os.path.relpath(REPORT_PATH, ROOT)


if __name__ == "__main__":
    st_path = os.path.join(ROOT, "assets", "state.json")
    with open(st_path, "r", encoding="utf-8") as f:
        generate(json.load(f))
    print(f"验收报告已生成: {os.path.relpath(REPORT_PATH, ROOT)}")
