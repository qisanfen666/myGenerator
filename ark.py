# -*- coding: utf-8 -*-
"""火山方舟 Ark API 客户端：Seedream 文生图/参考图、Seedance 图生视频、豆包视觉 VLM。

- 真实模式：ARK_API_KEY 存在且未强制 --mock 时走 REST（OpenAI 兼容风格端点）
- Mock 模式：无 Key 或 MOCK=1 时生成占位资产，判定走确定性剧本，零成本跑通全链路

官方文档：https://docs.volcengine.com/docs/82379/1951250（Seedream→Seedance 首帧生视频）
"""
import base64
import json
import mimetypes
import os
import time
from pathlib import Path

import requests

try:  # dotenv 仅在项目根有 .env 时生效
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except ImportError:
    pass

ROOT = Path(__file__).parent
ASSETS = ROOT / "assets"

BASE_URL = os.getenv("ARK_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3")
API_KEY = os.getenv("ARK_API_KEY", "")
MODEL_IMAGE = os.getenv("ARK_MODEL_IMAGE", "doubao-seedream-4-0-250828")
MODEL_VIDEO = os.getenv("ARK_MODEL_VIDEO", "doubao-seedance-1-0-lite-i2v-250428")
MODEL_VIDEO_DRAFT = os.getenv("ARK_MODEL_VIDEO_DRAFT", MODEL_VIDEO)  # draft 低成本档（M2 路由）
MODEL_VIDEO_FINAL = os.getenv("ARK_MODEL_VIDEO_FINAL", MODEL_VIDEO)  # final 高清档
MODEL_VLM = os.getenv("ARK_MODEL_VLM", "doubao-1-5-vision-pro-32k-250115")
IMAGE_SIZE = os.getenv("ARK_IMAGE_SIZE", "2K")
VIDEO_RESOLUTION_DRAFT = os.getenv("ARK_VIDEO_DRAFT", "480p")
VIDEO_RESOLUTION_FINAL = os.getenv("ARK_VIDEO_FINAL", "1080p")
FORCE_MOCK = os.getenv("MOCK", "") in ("1", "true", "True")

TIMEOUT = 120


def mode() -> str:
    return "mock" if (FORCE_MOCK or not API_KEY) else "real"


def set_mock(force: bool) -> None:
    """pipeline --mock 时强制 mock（已填 Key 也不打真实 API）。"""
    global FORCE_MOCK
    FORCE_MOCK = force


def _check(r: requests.Response) -> None:
    """报错时带出响应体（模型未开通/欠费等业务错误都在 body 里）。"""
    if r.status_code >= 400:
        raise RuntimeError(f"Ark API {r.status_code}: {r.text[:300]}")


# ---------------------------------------------------------------- 公共工具

def _headers() -> dict:
    return {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}


def _data_url(path: str) -> str:
    mime = mimetypes.guess_type(path)[0] or "image/png"
    with open(path, "rb") as f:
        return f"data:{mime};base64,{base64.b64encode(f.read()).decode()}"


def _download(url: str, dest: Path) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with requests.get(url, stream=True, timeout=TIMEOUT) as r:
        _check(r)
        with open(dest, "wb") as f:
            for chunk in r.iter_content(8192):
                f.write(chunk)
    return str(dest.relative_to(ROOT))


# ---------------------------------------------------------------- Mock 资产

MOCK_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQAB"
    "h6FO1AAAAABJRU5ErkJggg=="  # 1x1 占位
)


def _mock_image(path: Path, label: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:  # 有 Pillow 则画占位图便于肉眼查看，否则 1x1 png
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (512, 288), (235, 190, 120))
        ImageDraw.Draw(img).text((20, 20), label, fill=(60, 40, 20))
        img.save(path)
    except ImportError:
        path.write_bytes(MOCK_PNG)
    return str(path.relative_to(ROOT))


def _mock_video(path: Path, label: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"MOCK VIDEO 占位文件（非真实 mp4）\n{label}\n", encoding="utf-8")
    return str(path.relative_to(ROOT))


# ---------------------------------------------------------------- 生成接口

def generate_image(prompt: str, dest: Path, ref_image: str | None = None,
                   seed: int | None = None) -> str:
    """文生图 / 参考图生图（Seedream）。返回相对 assets 根的路径。"""
    if mode() == "mock":
        return _mock_image(dest, f"IMG {dest.stem} seed={seed}")
    body = {"model": MODEL_IMAGE, "prompt": prompt, "size": IMAGE_SIZE,
            "response_format": "url", "watermark": False}
    if ref_image:
        body["image"] = [_data_url(ref_image)]
    if seed is not None:
        body["seed"] = seed
    r = requests.post(f"{BASE_URL}/images/generations", headers=_headers(),
                      json=body, timeout=TIMEOUT)
    _check(r)
    item = r.json()["data"][0]
    url = item.get("url") or f"data:image/png;base64,{item['b64_json']}"
    if url.startswith("data:"):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(base64.b64decode(url.split(",", 1)[1]))
        return str(dest.relative_to(ROOT))
    return _download(url, dest)


def generate_video(image_path: str, prompt: str, dest: Path,
                   resolution: str = "480p", duration: int = 5,
                   seed: int | None = None, model: str | None = None) -> dict:
    """图生视频（Seedance，异步任务轮询）。返回 {"path", "usage", "url"}；
    url 为远端视频地址（真实模式供 VLM 视频判定用），mock 模式为 None。"""
    if mode() == "mock":
        path = _mock_video(dest, f"VIDEO {dest.stem} {resolution} {duration}s")
        return {"path": path, "usage": None, "url": None}
    text = f"{prompt} --resolution {resolution} --duration {duration}"
    if seed is not None:
        text += f" --seed {seed}"
    body = {"model": model or MODEL_VIDEO, "content": [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {"url": _data_url(str(ROOT / image_path))}},
    ]}
    r = requests.post(f"{BASE_URL}/contents/generations/tasks",
                      headers=_headers(), json=body, timeout=TIMEOUT)
    _check(r)
    task_id = r.json()["id"]
    # 轮询任务直至完成（最长 10 分钟）
    for _ in range(60):
        time.sleep(10)
        p = requests.get(f"{BASE_URL}/contents/generations/tasks/{task_id}",
                         headers=_headers(), timeout=TIMEOUT)
        _check(p)
        task = p.json()
        if task["status"] == "succeeded":
            video_url = task["content"]["video_url"]
            return {"path": _download(video_url, dest),
                    "usage": task.get("usage"), "url": video_url}
        if task["status"] == "failed":
            raise RuntimeError(f"视频任务失败: {task.get('error')}")
    raise TimeoutError(f"视频任务超时: {task_id}")


def vlm_check(text: str, images: list[str], video_url: str | None = None) -> dict:
    """VLM 判定：文本提示 + 参考图/产物图（+ 可选远端视频 url），返回解析后的 JSON。

    判定为幂等读操作，网络抖动（ReadTimeout/ConnectionError）自动重试至多 3 次；
    生成类接口不加重试（任务提交超时后重试可能重复创建任务导致双倍扣费）。
    """
    if mode() == "mock":
        return {"_mock": True}  # 判定内容由 judge.mock_verdict 决定
    content = [{"type": "text", "text": text}]
    for img in images:
        content.append({"type": "image_url", "image_url": {"url": _data_url(img)}})
    if video_url:
        content.append({"type": "video_url", "video_url": {"url": video_url}})
    body = {"model": MODEL_VLM, "messages": [
        {"role": "user", "content": content}], "temperature": 0}
    last_exc: Exception | None = None
    for i in range(3):
        try:
            r = requests.post(f"{BASE_URL}/chat/completions", headers=_headers(),
                              json=body, timeout=TIMEOUT)
            break
        except (requests.Timeout, requests.ConnectionError) as e:
            last_exc = e
            print(f"[vlm] 网络异常第{i + 1}次，{10 * (i + 1)}s 后重试: {e}")
            time.sleep(10 * (i + 1))
    else:
        raise last_exc
    _check(r)
    raw = r.json()["choices"][0]["message"]["content"]
    # 容错提取 JSON（模型可能包裹 ```json 围栏）
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end < 0:
        raise ValueError(f"VLM 输出无法解析为 JSON: {raw[:200]}")
    return json.loads(raw[start:end + 1])
