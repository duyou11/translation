"""Pure-offline lightweight OCR engine (RapidOCR ONNX, zero PyTorch) + async QThread worker."""

from __future__ import annotations

import io
import re
import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QBuffer, QIODevice, QThread, Signal
from PySide6.QtGui import QImage

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_BULLET_START_RE = re.compile(r"^(?:[-*•·▪▸▶]|\d+[.)、]|\([0-9a-zA-Z]+\))\s*")
_SENTENCE_END_RE = re.compile(r"""[.!?。！？:：]["'”’)\]]*\s*$""")

SUPPORTED_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff")


def qimage_to_png_bytes(image: QImage) -> bytes:
    """Safely serialize a Qt QImage into PNG bytes on the GUI thread for worker handoff."""
    if image.isNull():
        return b""
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buf, "PNG")
    data = bytes(buf.data())
    buf.close()
    return data


def _join_adjacent_text(left: str, right: str) -> str:
    """Join two adjacent OCR fragments with English spacing or seamless CJK concatenation."""
    left_s = left.rstrip()
    right_s = right.lstrip()
    if not left_s:
        return right_s
    if not right_s:
        return left_s
    # Handle hyphenated English word wrap at line end (e.g. "trans-" + "lation")
    if left_s.endswith("-") and len(left_s) >= 2 and left_s[-2].isalpha() and right_s[0].isalpha():
        return left_s[:-1] + right_s
    # No extra space between two Chinese characters
    if _CJK_CHAR_RE.search(left_s[-1]) and _CJK_CHAR_RE.search(right_s[0]):
        return left_s + right_s
    return f"{left_s} {right_s}"


def reconstruct_ocr_text(raw_results: list) -> str:
    """Sort RapidOCR bounding boxes into reading order and merge wrapped visual lines cleanly."""
    if not raw_results:
        return ""

    items: list[tuple[float, float, float, float, str]] = []
    for entry in raw_results:
        if not entry or len(entry) < 2:
            continue
        box = entry[0]
        text = str(entry[1] or "").strip()
        score = float(entry[2]) if len(entry) >= 3 and entry[2] is not None else 1.0
        if not text or score < 0.35:
            continue
        try:
            xs = [float(pt[0]) for pt in box]
            ys = [float(pt[1]) for pt in box]
            x1, x2 = min(xs), max(xs)
            y1, y2 = min(ys), max(ys)
            items.append((y1, y2, x1, x2, text))
        except Exception:
            items.append((0.0, 16.0, 0.0, 100.0, text))

    if not items:
        return ""

    # Group boxes into visual horizontal lines based on vertical center overlap
    items.sort(key=lambda it: ((it[0] + it[1]) / 2.0, it[2]))
    visual_lines: list[list[tuple[float, float, float, float, str]]] = []
    for item in items:
        y1, y2, _x1, _x2, _txt = item
        cy = (y1 + y2) / 2.0
        h = max(8.0, y2 - y1)
        placed = False
        for line in visual_lines:
            ly1 = min(it[0] for it in line)
            ly2 = max(it[1] for it in line)
            lcy = (ly1 + ly2) / 2.0
            lh = max(8.0, ly2 - ly1)
            if abs(cy - lcy) <= max(h, lh) * 0.55:
                line.append(item)
                placed = True
                break
        if not placed:
            visual_lines.append([item])

    # Sort each visual line left-to-right and compute line geometry
    merged_lines: list[tuple[float, float, float, float, str]] = []
    for line in visual_lines:
        line.sort(key=lambda it: it[2])
        ly1 = min(it[0] for it in line)
        ly2 = max(it[1] for it in line)
        lx1 = min(it[2] for it in line)
        lx2 = max(it[3] for it in line)
        line_text = ""
        for it in line:
            line_text = _join_adjacent_text(line_text, it[4])
        if line_text.strip():
            merged_lines.append((ly1, ly2, lx1, lx2, line_text.strip()))

    if not merged_lines:
        return ""
    merged_lines.sort(key=lambda ln: ln[0])

    # Merge wrapped lines belonging to the same paragraph while preserving real paragraph breaks
    paragraphs: list[str] = [merged_lines[0][4]]
    prev_y1, prev_y2, _prev_x1, _prev_x2, prev_text = merged_lines[0]
    for y1, y2, _x1, _x2, txt in merged_lines[1:]:
        prev_h = max(10.0, prev_y2 - prev_y1)
        cur_h = max(10.0, y2 - y1)
        avg_h = (prev_h + cur_h) / 2.0
        v_gap = y1 - prev_y2

        starts_bullet = bool(_BULLET_START_RE.match(txt))
        is_large_gap = v_gap > avg_h * 0.85
        prev_ended_short = bool(_SENTENCE_END_RE.search(prev_text)) and v_gap > avg_h * 0.45

        if starts_bullet or is_large_gap or prev_ended_short:
            paragraphs.append(txt)
        else:
            paragraphs[-1] = _join_adjacent_text(paragraphs[-1], txt)

        prev_y1, prev_y2, prev_text = y1, y2, txt

    return "\n".join(p.strip() for p in paragraphs if p.strip()).strip()


class LocalOCREngine:
    """Thread-safe lazy singleton hosting RapidOCR (PP-OCRv4 ONNX, zero PyTorch)."""

    _lock = threading.Lock()
    _ocr = None

    @classmethod
    def _ensure_loaded(cls):
        if cls._ocr is not None:
            return cls._ocr
        with cls._lock:
            if cls._ocr is not None:
                return cls._ocr
            try:
                from rapidocr_onnxruntime import RapidOCR
            except ImportError as exc:
                raise RuntimeError(
                    "尚未安装本地轻量 OCR 引擎 rapidocr-onnxruntime。\n"
                    "请在当前环境中执行：python -m pip install rapidocr-onnxruntime pillow"
                ) from exc
            cls._ocr = RapidOCR()
            return cls._ocr

    @classmethod
    def recognize(cls, image_bytes: Optional[bytes] = None, image_path: Optional[str] = None) -> str:
        """Run offline OCR on PNG/JPEG bytes or an image file path and return clean text."""
        import numpy as np
        from PIL import Image, ImageOps

        if image_bytes:
            pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        elif image_path:
            path = Path(image_path)
            if not path.is_file():
                raise FileNotFoundError(f"找不到图片文件：{path}")
            pil_img = Image.open(path).convert("RGB")
        else:
            raise ValueError("未提供可识别的图片数据。")

        # Downscale extreme ultra-4K images gently for speed; upscale tiny tight snips for crisp text
        w, h = pil_img.size
        max_side = 2400
        if max(w, h) > max_side:
            scale = max_side / float(max(w, h))
            pil_img = pil_img.resize(
                (max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS
            )
        elif min(w, h) < 110 and max(w, h) < 1100:
            pil_img = pil_img.resize((w * 2, h * 2), Image.Resampling.LANCZOS)

        # Pad tightly cropped screenshots with their own edge background color (boosts DBNet English accuracy)
        raw_np = np.array(pil_img)
        edge_pixels = np.concatenate(
            [raw_np[0, :, :], raw_np[-1, :, :], raw_np[:, 0, :], raw_np[:, -1, :]], axis=0
        )
        bg_rgb = tuple(int(v) for v in np.median(edge_pixels, axis=0))
        padded = ImageOps.expand(pil_img, border=32, fill=bg_rgb)

        # RapidOCR/OpenCV expects BGR channel order
        img_bgr = np.ascontiguousarray(np.array(padded)[:, :, ::-1])
        engine = cls._ensure_loaded()
        result, _elapse = engine(img_bgr)
        if not result:
            return ""
        return reconstruct_ocr_text(result)


class OCRWorker(QThread):
    """Runs offline RapidOCR recognition off the Qt UI thread."""

    finished_text = Signal(str)
    error_occurred = Signal(str)

    def __init__(
        self,
        image_bytes: Optional[bytes] = None,
        image_path: Optional[str] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._image_bytes = image_bytes
        self._image_path = image_path
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            text = LocalOCREngine.recognize(
                image_bytes=self._image_bytes,
                image_path=self._image_path,
            )
            if self._cancelled:
                return
            if not text.strip():
                self.error_occurred.emit("图片中未识别到清晰的文字，请尝试放大截图或换更清晰的图片。")
                return
            self.finished_text.emit(text.strip())
        except Exception as exc:
            if not self._cancelled:
                self.error_occurred.emit(f"本地 OCR 识图失败：{exc}")
