# AIGC 短片自动生成产线（卡点式流水线）

把"抽卡式"AI 视频生成改造成**带质检的确定性生产**：剧本资产冻结后，按
**参考图 → 首帧 → 草稿 → 成片** 四级工序逐级生成，每道工序由多模态
LLM-as-judge 三态判定卡点，废片只回退本工序、绝不全片重跑。
全流程无人值守，支持预算熔断与断点续跑。

> 真实计费端到端验证（火山方舟 Ark API，2026-12）：
> 6 镜 30s 短片成本 **¥43.60**，5/6 镜交付，角色变脸率 **0**，
> **97%** 的质量问题在低成本档拦截，32 个问题逐条可归因，零全片重跑。

## 架构

```mermaid
flowchart LR
  A[C0 剧本 Bible 冻结] --> B[C1 参考图锚点]
  B --> C[C2 首帧]
  C --> D[C3 草稿 480p]
  D --> E[C4 成片 720p]
  E --> F[C5 拼接 + 验收报告]
  J[LLM-as-judge<br/>三态判定]
  J -.卡点.-> B
  J -.卡点.-> C
  J -.卡点.-> D
  J -.卡点.-> E
  D -- REGENERATE 局部重跑 --> D
  E -- REGENERATE 局部重跑 --> E
```

- **LLM-as-judge**：VLM 读 ref 锚点图 + 首帧图 +（草稿/成片）视频，
  按维度 rubric 输出三态判定（PASS / REGENERATE / FAIL）与逐维 reason；
  `temperature=0` + 强制 JSON，每次判定记账，问题登记到"维度 × 发现阶段"。
- **成本路由**：draft 走 mini 480p（约 ¥1.4/条），final 走标准档 720p
  （约 ¥2.4/条），先便宜档过滤再贵档出片；账本自动记账，累计达
  `--max-budget` 熔断中止，进度可保存续跑。
- **断点续跑**：全部状态落盘 `state.json`，FAILED 镜可 `--retry-failed`
  复活（配合调大 `--max-regen`），重跑 seed 偏移避免复现坏片。

## 六指标实测

| 指标 | 实测值 | 判定 |
|---|---|---|
| 变脸率（M1） | 首跑 0/6，重跑后残留 0 | PASS |
| draft:final 成本比（M2） | 1:0.72（倒挂，见下） | FAIL→踩坑 |
| 局部重跑收敛（M3） | 4/6 镜 ≤2 次通过 + 零全片重跑 | PASS |
| 复杂度失败率差（M4） | 方向不成立，口径需修正 | PASS-修正 |
| draft 查全率（M5） | 31/32 问题在 draft 拦截（97%） | PASS |
| 交付齐备度（M6） | 成片/卡点记录/账本/踩坑/修正方案 5 项齐备 | PASS |

## 数据修正了什么（M2 踩坑复盘）

纸面假设"低成本档：高成本档价差 1:10"，实测发现 Seedance 按 usage
token 计费，真实价差仅约 **1:1.7**（mini 480p ≈ ¥1.4/条 vs 720p ≈ ¥2.4/条）；
draft 侧重跑摊薄后单条均价甚至倒挂（1:0.72）。

由此重算确认制的价值边界：**final 层次数 < 41% × draft 层次数才省钱**
（本次 6/17 = 35%，勉强及格）。结论：双档确认制的核心价值不在省 API
费用，而在**人工看片替代 + 全程可追溯 + 质检一致性**；成本优势需要
判定宽严校准（细节类不拦）与大价差场景共同成立。v2 方向：
判定宽严两档、并行 best-of-N 候选、C4 后加人工终审。

## 快速开始

```bash
pip install -r requirements.txt

# 零成本演练全链路（mock 判定剧本，无需 API Key）
python pipeline.py --mock

# 真实模式（火山方舟）：复制 .env.example 为 .env，填入 ARK_API_KEY
# 与账号实际开通的模型 ID（方舟"在线推理-开通管理"页为准）
python pipeline.py --max-budget 60
```

| CLI 选项 | 说明 |
|---|---|
| `--mock` | 强制 mock（零成本走通全链路） |
| `--reset` | 清空 state 重跑 |
| `--retry-failed` | 复活 FAILED 镜（配合调大 `--max-regen`） |
| `--concat-only` | 只做 ffmpeg 拼接 |
| `--max-regen N` | 每镜每卡点最大重跑次数（默认 2） |
| `--max-budget X` | 预算熔断线（默认 60 元） |
| `--style-override` | 风控降级：全片追加风格约束（如动漫插画风） |

## 目录结构

```
├── pipeline.py          # 9 节点主编排（C0 冻结 → C5 拼接报告）
├── ark.py               # 火山方舟客户端（生图/异步视频轮询/VLM 判定 + mock）
├── judge.py             # rubric 三态判定 + mock 判定剧本
├── state.py             # 镜头状态机 + state.json 持久化
├── ledger.py            # 成本账本
├── regenerate.py        # 重跑策略轮换记录
├── report.py            # M1-M6 验收报告自动生成
├── concat.py            # ffmpeg 拼接
├── shots.json           # C0 冻结资产：Bible + 6 镜分镜（机器可读）
├── 01-剧本与世界Bible.md  # C0 冻结源文档
├── 02-执行手册与记录.md   # 手工流程版记录表模板
└── AIGC视频产线-SOP.md    # 新片接入规程（v1.0，实战验证版）
```

> 运行产物（成片 mp4、首帧/参考图、state.json、验收报告）生成在 `assets/`，
> 不入库。

## 平台风控应对（实战沉淀）

- **写实人像拦截**：Seedance 对输入图有真人检测，写实近景人像会被
  确定性拦截（图级判定，换 seed 无效）。对策：`--style-override` 全片
  追加风格约束降级为明确的虚构角色风格（本次实战采用动漫插画风）。
- **运镜漂移**：prompt 无运镜词时模型默认持续推近。对策：运镜/景别
  强指令前置注入视频 prompt（详见 `pipeline.py` 的 `_CAMERA_HINT`）。
