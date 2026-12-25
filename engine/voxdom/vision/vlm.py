"""Vision fallback: screenshot the active window and ask a vision-language model.

Used by the agent's `look` tool when the accessibility tree does not contain
what the user means (canvas content, images, charts, colors). Coordinates in
the answer are converted into the environment's click space so the agent can
follow up with `click_point`.
"""
from __future__ import annotations

import asyncio
import base64
import gc
import io
import os
import re
import tempfile
import time

DEFAULT_VLM = os.environ.get("VOXDOM_VLM", "mlx-community/Qwen3.5-4B-4bit")
MAX_WIDTH = 1280
KEEP_S = 180   # it takes gigabytes, and most commands never need it: unloaded when not used for this long

PROMPT = ("You are looking at a screenshot of the user's screen. Answer the question briefly (1-2 sentences). "
          "If the answer involves where something is, include its center as (x, y) with x and y from 0 to 1000 "
          "relative to the image width and height. Question: {q}")

_POINT = re.compile(r"\(\s*(\d{1,4}(?:\.\d+)?)\s*,\s*(\d{1,4}(?:\.\d+)?)\s*\)")


class Vision:
    def __init__(self, worker, model_id: str = DEFAULT_VLM):
        self.worker = worker
        self.model_id = model_id
        self.model = None
        self.processor = None
        self._timer: asyncio.TimerHandle | None = None

    def _unload(self) -> None:
        self.model = self.processor = None
        gc.collect()
        import mlx.core as mx
        mx.clear_cache()

    def _unload_later(self) -> None:
        if self._timer:
            self._timer.cancel()
        # In the worker's queue, so never while it's answering.
        self._timer = asyncio.get_running_loop().call_later(KEEP_S, lambda: self.worker.submit(self._unload))

    def _load(self):
        if self.model is None:
            from mlx_vlm import load
            self.model, self.processor = load(self.model_id)

    def _ask(self, image_path: str, question: str) -> str:
        from mlx_vlm import generate
        from mlx_vlm.prompt_utils import apply_chat_template
        self._load()
        prompt = apply_chat_template(self.processor, self.model.config, PROMPT.format(q=question),
                                     num_images=1, enable_thinking=False)
        r = generate(self.model, self.processor, prompt, image=[image_path], max_tokens=160,
                     temperature=0.0, verbose=False)
        return (getattr(r, "text", r) or "").strip()

    async def look(self, question: str, env) -> str:
        t0 = time.perf_counter()
        png, frame = await _capture(env)
        from PIL import Image
        img = Image.open(io.BytesIO(png)).convert("RGB")
        if img.width > MAX_WIDTH:
            img = img.resize((MAX_WIDTH, round(img.height * MAX_WIDTH / img.width)))
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            img.save(f, "PNG")
            path = f.name
        try:
            answer = await asyncio.wrap_future(self.worker.submit(self._ask, path, question))
        finally:
            os.unlink(path)
            self._unload_later()

        # Map 0-1000 normalized points to the environment's coordinate space.
        fx, fy, fw, fh = frame

        def conv(m):
            x, y = float(m.group(1)), float(m.group(2))
            if x > 1000 or y > 1000:  # model answered in image pixels
                x, y = x / img.width * 1000, y / img.height * 1000
            return f"({fx + x / 1000 * fw:.0f},{fy + y / 1000 * fh:.0f})"

        answer = _POINT.sub(conv, answer)
        return f"{answer} [vision {round((time.perf_counter() - t0) * 1000)} ms]"


async def _capture(env) -> tuple[bytes, tuple[float, float, float, float]]:
    """PNG bytes plus the frame (x, y, w, h) the image covers, in click coordinates."""
    from ..browser.session import BrowserSession
    if isinstance(env, BrowserSession):
        page = env.page or await env.refresh_page()
        m = await page.send("Page.getLayoutMetrics")
        vp = m["cssVisualViewport"]
        r = await page.send("Page.captureScreenshot", {"format": "png"})
        return base64.b64decode(r["data"]), (0.0, 0.0, float(vp["clientWidth"]), float(vp["clientHeight"]))
    r = await env.capture(MAX_WIDTH)
    if r.get("error"):
        raise RuntimeError(r["error"])
    return base64.b64decode(r["png_base64"]), tuple(r["frame"])
