# -*- coding: utf-8 -*-
"""AIGC 视频产线主编排：9 节点全自动流水线（火山方舟 API / mock 双模式）。

节点编排（对齐交接文档 §6.3 六道卡点）：
  N1 载入C0冻结资产 → N2 生成ref → N3 ref卡点 → N4 逐镜首帧 → N5 首帧卡点(M1)
  → N6 逐镜draft → N7 draft卡点+局部重跑(M3/M5/M4) → N8 final+卡点(M2/M5)
  → N9 ffmpeg拼接 + 验收报告(M1-M6)

用法：
  python pipeline.py                # 自动：有 ARK_API_KEY 走真实模式，否则 mock
  python pipeline.py --mock         # 强制 mock（零成本演练全链路）
  python pipeline.py --reset        # 清空 state 重跑
  python pipeline.py --retry-failed # 复活 FAILED 镜（配合调大 --max-regen；绝不全片重跑）
  python pipeline.py --concat-only  # 只做 N9 拼接（装好 ffmpeg 后补跑）
  python pipeline.py --max-regen 2  # 每镜每卡点最大重跑次数（默认2，对齐M3验收值）
"""
import argparse
import json
import os
import sys
from pathlib import Path

import ark
import concat
import judge
import ledger
import regenerate
import report
import state as st

ROOT = Path(os.path.dirname(os.path.abspath(__file__)))
state: dict = {}
max_regen: int = 2
max_budget: float = 60.0

try:  # Windows 控制台中文输出兜底
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


STYLE_OVERRIDE = ""


def load_bible() -> dict:
    with open(os.path.join(ROOT, "shots.json"), "r", encoding="utf-8") as f:
        bible = json.load(f)
    if STYLE_OVERRIDE:  # 平台风控强制风格降级：后置风格指令压制写实描述，冻结资产不动
        suffix = "。" + STYLE_OVERRIDE
        bible["ref_prompt"] += suffix
        for s in bible["shots"]:
            s["prompt"] += suffix
    return bible


def _seed(shot_id: str, attempt: int) -> int:
    return int(shot_id) * 101 + (attempt - 1) * 97


def _judge(stage: str, who: str, attempt: int, prompt: str,
           images: list[str], video_url: str | None = None) -> dict:
    """统一判定入口：真实模式走 VLM，mock 模式走确定性剧本；每次判定记账。"""
    try:
        result = ark.vlm_check(prompt, images, video_url=video_url)
    except Exception as e:
        if video_url is None:
            raise
        st.event(state, stage, f"VLM 视频判定失败，降级为首帧图判定：{str(e)[:120]}")
        result = ark.vlm_check(prompt, images)
    if result.get("_mock"):
        result = (judge.mock_final_result(who) if stage == "C4"
                  else judge.mock_verdict(stage, who, attempt))
    ledger.log(state, "judge", who, f"{stage} 判定 a{attempt}")
    return result


def _handle_problems(who: str, problems: list[dict], stage: str) -> None:
    """问题登记（M5 数据源）：C2/C3 归 draft 侧，C4 归 final 侧。"""
    side = "final" if stage == "C4" else "draft"
    for p in problems:
        st.problem(state, who, p.get("dim", "?"), p.get("desc", ""), side)


def _budget(stage: str) -> None:
    """真实模式预算熔断：账本累计达上限即中止（mock 模拟账本非真实扣费，不检查）。"""
    if state.get("mode") != "real":
        return
    grand = ledger.summary(state)["grand"]
    if grand >= max_budget:
        st.save(state)
        raise RuntimeError(
            f"预算熔断：累计 ¥{grand:.2f} ≥ 上限 ¥{max_budget:.2f}，{stage} 生成前中止。"
            "进度已保存，可调大 --max-budget 后 --retry-failed 续跑")


_CAMERA_HINT = {
    "固定": "镜头完全固定静止：禁止推近、拉远、变焦，景别全程不变",
    "缓慢推近": "镜头极缓慢匀速推近，推近幅度轻微，节奏平缓",
    "横移跟拍": "镜头水平横移跟拍人物，与人物距离保持不变，禁止推近",
    "缓缓拉远": "镜头缓慢匀速拉远并微微升起，节奏平缓",
}


def _video_prompt(shot: dict) -> str:
    """视频 prompt 注入运镜/景别控制指令。

    踩坑（镜1/镜2 实测）：Bible prompt 不含运镜词时 Seedance 默认持续推近，
    "固定"被模型忽略；官方 camera_fixed 参数对 Seedance 2.0 与参考图场景均不支持，
    只能 prompt 级强指令控制（指令前置权重高）。
    """
    hint = _CAMERA_HINT.get(shot["camera"], f"运镜：{shot['camera']}")
    return f"{hint}。景别保持{shot['shot_size']}。{shot['prompt']}"


def _safe_video(sid: str, bible_shot: dict, shot_st: dict, dest: Path,
                resolution: str, seed: int, model: str) -> dict:
    """图生视频 + 真人风控自动重试。

    踩坑（镜2 实测）：Seedance 输入图有真人检测，AI 写实人像可能被误拦
    （InputImageSensitiveContentDetected，400 不计费）。策略：换 seed 重出首帧
    （附轻风格化提示降低写实度）→ 补一次 VLM 一致性判定（记录不阻断）→ 重新提交，最多 3 轮。
    """
    for risk_try in range(3):
        try:
            return ark.generate_video(shot_st["first_frame"]["path"], _video_prompt(bible_shot),
                                      dest, resolution=resolution,
                                      duration=load_bible()["duration"],
                                      seed=seed, model=model)
        except RuntimeError as e:
            if "SensitiveContent" not in str(e) or risk_try == 2:
                raise
            st.event(state, "C2", f"镜{sid} 首帧触发真人风控（第{risk_try + 1}次），重出首帧再试")
            ff = shot_st["first_frame"]
            n = len(ff["judges"]) + 1
            new_seed = _seed(sid, n) + 31
            path = ark.generate_image(
                bible_shot["prompt"] + "。风格约束：虚拟角色形象，非真实人物肖像",
                st.ASSETS / "first_frame" / f"S{sid}_r{n}.png",
                ref_image=str(ROOT / state["ref"]["path"]), seed=new_seed)
            ledger.log(state, "C2", sid, f"风控重出首帧 a{n} seed={new_seed}")
            ff["path"] = path
            result = _judge("C2", sid, n,
                            judge.rubric(judge.C2_DIMS,
                                         f"图1=ref锚点，图2=镜{sid}首帧（真人风控重出版）。"
                                         f"景别={shot_st['meta']['shot_size']}。画面内容：{bible_shot['prompt']}"),
                            [str(ROOT / state["ref"]["path"]), str(ROOT / path)])
            verdict, fails, problems = judge.parse(result)
            ff["judges"].append({"attempt": n, "verdict": verdict, "fails": fails})
            _handle_problems(sid, problems, "C2")
            st.save(state)


def _restyle_rewind() -> None:
    """风格覆盖回退：ref 与全部镜头回退重出（账本/问题登记/判定历史保留，attempts 重计）。

    踩坑（镜2 实测）：写实近景人像必触 Seedance 真人风控（换 seed 无效，图级别确定性拦截），
    全片转动漫插画风是唯一可交付路线。幂等：state 记录 style_override 签名，续跑不重复回退。
    """
    st.event(state, "RUN", f"风格覆盖启用：{STYLE_OVERRIDE[:36]}…，ref 与全部镜头回退重出（真人风控修正）")
    state["style_override"] = STYLE_OVERRIDE
    state["ref"]["status"] = "PENDING"
    for v in state["shots"].values():
        v["status"] = "PENDING"
        v["attempts"] = {"first_frame": 0, "draft": 0, "final": 0}
        v["first_frame"]["passed_attempt"] = None
        v["draft"]["passed_attempt"] = None
        v["final"]["path"] = None
    st.save(state)


# ---------------------------------------------------------------- 卡点节点

def n2_n3_ref() -> None:
    """N2 生成 ref / N3 ref 卡点（失败仅重出 ref，ref 是全链锚点）。"""
    ref = state["ref"]
    if ref["status"] == "DONE":
        st.event(state, "C1", "ref 已通过，跳过")
        return
    bible = load_bible()
    for attempt in range(1, 1 + max_regen + 1):
        _budget("C1 ref")
        path = ark.generate_image(bible["ref_prompt"], st.ASSETS / "ref" / "ref.png",
                                  seed=20261210 + attempt)
        ledger.log(state, "C1", "ref", f"ref a{attempt}")
        ref.update(attempts=attempt, path=path)
        result = _judge("C1", "ref", attempt,
                        judge.rubric(["角色", "构图"], "主角 ref 锚点图，将作全部镜头的角色参考"),
                        [str(ROOT / path)])
        verdict, fails, _ = judge.parse(result)
        ref["judges"].append({"attempt": attempt, "verdict": verdict, "fails": fails})
        if verdict == "PASS":
            ref["status"] = "DONE"
            st.event(state, "C1", f"ref 通过（第{attempt}次）→ 资产锚点锁定")
            st.save(state)
            return
        st.event(state, "C1", f"ref 第{attempt}次未过：{'/'.join(fails)}，重出 ref")
    ref["status"] = "FAILED"
    st.save(state)
    raise RuntimeError("C1 ref 重出耗尽仍失败——ref 是全链锚点，此处阻断（检查提示词/服务可用性）")


def run_shot(sid: str) -> None:
    """单镜流水：C2 → C3 → C4。任何卡点失败只回退本镜本阶段，绝不全片重跑。"""
    shot_st = state["shots"][sid]
    if shot_st["status"] == "FAILED":
        return  # 踩坑镜：跳过
    bible_shot = next(s for s in load_bible()["shots"] if s["id"] == sid)
    meta = shot_st["meta"]

    # ---- N4/N5 C2 首帧（角色维 fail = 变脸，M1 数据源） ----
    ff = shot_st["first_frame"]
    if ff["passed_attempt"] is None:
        start = shot_st["attempts"]["first_frame"] + 1
        for attempt in range(start, 1 + max_regen + 1):
            _budget(f"C2 镜{sid} 首帧")
            seed = _seed(sid, attempt)
            path = ark.generate_image(bible_shot["prompt"],
                                      st.ASSETS / "first_frame" / f"S{sid}.png",
                                      ref_image=str(ROOT / state["ref"]["path"]), seed=seed)
            ledger.log(state, "C2", sid, f"首帧 a{attempt} seed={seed}")
            shot_st["attempts"]["first_frame"] = attempt
            ff["path"] = path
            result = _judge("C2", sid, attempt,
                            judge.rubric(judge.C2_DIMS,
                                         f"图1=ref锚点，图2=镜{sid}首帧。景别={meta['shot_size']}。"
                                         f"画面内容：{bible_shot['prompt']}"),
                            [str(ROOT / state["ref"]["path"]), str(ROOT / path)])
            verdict, fails, problems = judge.parse(result)
            ff["judges"].append({"attempt": attempt, "verdict": verdict, "fails": fails})
            _handle_problems(sid, problems, "C2")
            if verdict == "PASS":
                ff["passed_attempt"] = attempt
                st.set_status(state, sid, "DRAFT")
                st.event(state, "C2", f"镜{sid} 首帧通过（第{attempt}次）")
                break
            if verdict == "FAIL" or attempt == 1 + max_regen:
                break  # 结构性失败或重跑耗尽
            st.set_status(state, sid, "REGENERATE")
            regenerate.record_action(state, sid, attempt + 1, fails)
        if ff["passed_attempt"] is None:
            st.set_status(state, sid, "FAILED")
            st.event(state, "C2", f"镜{sid} 首帧未过 → FAILED，转踩坑，后续卡点跳过")
            return

    # ---- N6/N7 C3 草稿（五维打卡 + 局部重跑：M3/M4/M5 数据源） ----
    draft = shot_st["draft"]
    if draft["passed_attempt"] is None:
        start = shot_st["attempts"]["draft"] + 1
        for attempt in range(start, 1 + max_regen + 1):
            _budget(f"C3 镜{sid} draft")
            seed = _seed(sid, attempt) + 7
            dest = st.ASSETS / "draft" / f"S{sid}_a{attempt}.mp4"
            try:
                res = _safe_video(sid, bible_shot, shot_st, dest,
                                  ark.VIDEO_RESOLUTION_DRAFT, seed, ark.MODEL_VIDEO_DRAFT)
            except RuntimeError as e:
                if "SensitiveContent" not in str(e):
                    raise
                st.set_status(state, sid, "FAILED")
                st.event(state, "C3", f"镜{sid} 首帧真人风控重试耗尽 → FAILED，转踩坑")
                return
            ledger.log(state, "C3", sid, f"draft a{attempt} seed={seed}", res["usage"])
            shot_st["attempts"]["draft"] = attempt
            draft["paths"].append(res["path"])
            result = _judge("C3", sid, attempt,
                            judge.rubric(judge.C3_DIMS,
                                         f"镜{sid}草稿视频。景别={meta['shot_size']}，"
                                         f"运镜={meta['camera']}。画面内容：{bible_shot['prompt']}"),
                            [str(ROOT / ff["path"])], video_url=res["url"])
            verdict, fails, problems = judge.parse(result)
            draft["judges"].append({"attempt": attempt, "verdict": verdict, "fails": fails})
            _handle_problems(sid, problems, "C3")
            if verdict == "PASS":
                draft["passed_attempt"] = attempt
                st.set_status(state, sid, "FINAL")
                st.event(state, "C3", f"镜{sid} draft 通过（第{attempt}次）")
                break
            if verdict == "FAIL" or attempt == 1 + max_regen:
                break
            st.set_status(state, sid, "REGENERATE")
            regenerate.record_action(state, sid, attempt + 1, fails)
        if draft["passed_attempt"] is None:
            st.set_status(state, sid, "FAILED")
            st.event(state, "C3", f"镜{sid} draft 未过 → FAILED，转踩坑")
            return

    # ---- N8 C4 final（M2 成本 + M5 高清暴露问题） ----
    fin = shot_st["final"]
    if fin["path"] is None:
        _budget(f"C4 镜{sid} final")
        fin_retry = 1 if fin["judge"] else 0  # 曾 final 失败：seed 偏移换结果（同 seed 同首帧会重现同一视频）
        seed = _seed(sid, 1) + 13 + fin_retry * 101
        try:
            res = _safe_video(sid, bible_shot, shot_st,
                              st.ASSETS / "final" / f"S{sid}.mp4",
                              ark.VIDEO_RESOLUTION_FINAL, seed, ark.MODEL_VIDEO_FINAL)
        except RuntimeError as e:
            if "SensitiveContent" not in str(e):
                raise
            st.set_status(state, sid, "FAILED")
            st.event(state, "C4", f"镜{sid} final 真人风控重试耗尽 → FAILED，转踩坑")
            return
        ledger.log(state, "C4", sid, f"final {ark.VIDEO_RESOLUTION_FINAL} seed={seed}", res["usage"])
        fin["path"] = res["path"]
        result = _judge("C4", sid, 1 + fin_retry,
                        judge.rubric(judge.C4_DIMS, f"镜{sid}成片，重点查高清后才可见的问题"),
                        [str(ROOT / ff["path"])], video_url=res["url"])
        verdict, fails, problems = judge.parse(result)
        fin["judge"] = {"verdict": verdict, "fails": fails}
        _handle_problems(sid, problems, "C4")
        if verdict == "PASS":
            st.set_status(state, sid, "DONE")
            st.event(state, "C4", f"镜{sid} final 通过 → DONE")
        else:
            st.set_status(state, sid, "FAILED")
            st.event(state, "C4", f"镜{sid} final 未过 → FAILED，转踩坑")


# ---------------------------------------------------------------- 编排

def run(args) -> None:
    global state, max_regen, max_budget, STYLE_OVERRIDE
    max_regen = args.max_regen
    max_budget = (args.max_budget if args.max_budget is not None
                  else float(os.getenv("MAX_BUDGET", "60")))
    STYLE_OVERRIDE = args.style_override or ""

    if args.reset or not st.exists():
        bible = load_bible()
        state = st.reset(bible)
        st.event(state, "C0", "N1：C0 卡点 Bible 已冻结（01-剧本与世界Bible.md），资产载入完成")
    else:
        state = st.load()

    ark.set_mock(args.mock)  # --mock 时已填 Key 也不打真实 API
    state["mode"] = "mock" if args.mock else ark.mode()
    st.event(state, "RUN", f"模式={state['mode']} max_regen={max_regen}")

    if STYLE_OVERRIDE and not args.mock and state.get("style_override") != STYLE_OVERRIDE:
        _restyle_rewind()  # 首次启用风格覆盖：ref 与镜头回退重出（幂等签名防重复）

    n2_n3_ref()  # N2/N3

    ids = list(state["shots"].keys())
    if args.retry_failed:  # 局部复活：FAILED → PENDING（保留尝试计数，受 1+max_regen 封顶）
        for sid in ids:
            if state["shots"][sid]["status"] == "FAILED":
                st.set_status(state, sid, "PENDING")
                st.event(state, "RUN", f"镜{sid} FAILED 复活，重进流水")

    for sid in ids:  # N4-N8 逐镜流水
        run_shot(sid)

    # N9：拼接 + 验收报告
    finals = [state["shots"][sid]["final"]["path"] for sid in ids
              if state["shots"][sid]["final"]["path"]]
    if args.concat_only:
        output = concat.concat(finals) if finals else None
        st.event(state, "C5", f"拼接完成: {output}" if output else "拼接跳过（见原因）")
        return
    output = concat.concat(finals) if finals else None
    state["final_output"] = output
    st.event(state, "C5", f"成片: {output}" if output else "成片未拼接（见上方原因）")
    report_path = report.generate(state)
    st.event(state, "C5", f"验收报告: {report_path}")


def main() -> None:
    ap = argparse.ArgumentParser(description="AIGC 视频产线全自动流水线")
    ap.add_argument("--mock", action="store_true", help="强制 mock 模式（零成本演练）")
    ap.add_argument("--reset", action="store_true", help="清空 state 全新开始")
    ap.add_argument("--retry-failed", action="store_true", help="复活 FAILED 镜重试")
    ap.add_argument("--concat-only", action="store_true", help="只做拼接")
    ap.add_argument("--max-regen", type=int, default=2, help="每镜每卡点最大重跑次数")
    ap.add_argument("--max-budget", type=float, default=None,
                    help="真实模式预算熔断上限（元），默认读 MAX_BUDGET（60）")
    ap.add_argument("--style-override", default=None,
                    help="风格覆盖（真人风控修正）：追加到全部 prompt 的风格指令，ref/镜头回退重出")
    run(ap.parse_args())


if __name__ == "__main__":
    main()
