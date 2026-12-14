# -*- coding: utf-8 -*-
"""成本账本：每笔生成/判定自动记账，供 M2（draft:final 成本比）与总成本统计。

价格来源：.env 配置，缺省用下方默认值；真实模式下 Seedance 优先用 API 返回的
usage token 数折算，无 usage 时回退按条计价。mock 模式按同一价格模拟（mode=simulated）。
"""
import os

# 单位成本默认值（元）。与交接文档预估同量级，.env 可覆盖。
PRICE_SEEDREAM = float(os.getenv("PRICE_SEEDREAM", "0.15"))        # /张
PRICE_DRAFT = float(os.getenv("PRICE_SEEDANCE_DRAFT", "0.45"))     # /5s 480p 条
PRICE_FINAL = float(os.getenv("PRICE_SEEDANCE_FINAL", "2.60"))     # /5s 1080p 条
PRICE_PER_MTOK = float(os.getenv("PRICE_SEEDANCE_PER_MTOK", "15")) # /百万token（有 usage 时优先）
PRICE_VLM = float(os.getenv("PRICE_VLM_CALL", "0.01"))             # /次判定

_STAGE_ITEM = {
    "C1": ("seedream", PRICE_SEEDREAM),
    "C2": ("seedream", PRICE_SEEDREAM),
    "C3": ("seedance_draft", PRICE_DRAFT),
    "C4": ("seedance_final", PRICE_FINAL),
    "judge": ("vlm", PRICE_VLM),
}


def log(state: dict, stage: str, shot: str, note: str = "",
        usage: dict | None = None) -> float:
    """记一笔账。usage 含 completion_tokens 时按 token 折算（仅 Seedance）。"""
    item, unit = _STAGE_ITEM[stage]
    if usage and item.startswith("seedance"):
        tokens = usage.get("completion_tokens") or usage.get("total_tokens") or 0
        cost = tokens / 1e6 * PRICE_PER_MTOK
    else:
        cost = unit
    state["ledger"].append({
        "stage": stage, "item": item, "shot": shot, "unit_price": unit,
        "cost": round(cost, 4), "mode": state["mode"], "note": note,
    })
    return cost


def summary(state: dict) -> dict:
    """按镜汇总 + 全局汇总 + M2 比值。final 侧至少 1 镜实测才出比值。"""
    per_shot = {}
    for e in state["ledger"]:
        row = per_shot.setdefault(e["shot"], {"C1": 0, "C2": 0, "C3": 0, "C4": 0, "judge": 0})
        row[e["stage"]] = round(row[e["stage"]] + e["cost"], 4)
    total = {k: round(sum(r[k] for r in per_shot.values()), 4) for k in ("C1", "C2", "C3", "C4", "judge")}
    grand = round(sum(total.values()), 4)
    draft_avg = _avg(per_shot, "C3")
    final_avg = _avg(per_shot, "C4")
    ratio = round(final_avg / draft_avg, 2) if draft_avg > 0 and final_avg > 0 else None
    return {"per_shot": per_shot, "total": total, "grand": grand,
            "draft_avg_5s": draft_avg, "final_avg_5s": final_avg, "m2_ratio": ratio}


def _avg(per_shot: dict, stage: str) -> float:
    vals = [r[stage] for r in per_shot.values() if r[stage] > 0]
    return round(sum(vals) / len(vals), 4) if vals else 0.0


def markdown(state: dict) -> str:
    """账本 markdown 表（进入验收报告与成本账本交付物）。"""
    s = summary(state)
    lines = ["| 镜号 | C1 ref | C2 首帧 | C3 draft | C4 final | judge | 小计 |",
             "|---|---|---|---|---|---|---|"]
    for shot, row in sorted(s["per_shot"].items()):
        sub = round(sum(row.values()), 4)
        lines.append(f"| {shot} | {row['C1']} | {row['C2']} | {row['C3']} | "
                     f"{row['C4']} | {row['judge']} | {sub} |")
    lines.append(f"| **合计** | {s['total']['C1']} | {s['total']['C2']} | {s['total']['C3']} "
                 f"| {s['total']['C4']} | {s['total']['judge']} | **{s['grand']}** |")
    if s["m2_ratio"]:
        lines.append(f"\nM2 实测（同镜同时长口径）：draft 5s 均 ¥{s['draft_avg_5s']} : "
                     f"final 5s 均 ¥{s['final_avg_5s']} = **1:{s['m2_ratio']}**")
    return "\n".join(lines)
