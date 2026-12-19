"""Lazy-loaded offline translation backends (Argos Translate & Ollama) and phrase span alignment."""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.config import APP_ROOT, AppConfig


@dataclass(frozen=True)
class TextSpan:
    """Represents a clickable underlined word or phrase inside translated text."""

    start: int
    end: int
    text: str
    kind: str  # "word" | "phrase"


@dataclass(frozen=True)
class SyntaxSegment:
    """Represents a syntactic constituent (主语/谓语/宾语/表语/定语/状语/从句/连词) in an English passage."""

    start: int
    end: int
    text: str
    role: str
    color: str
    note: str = ""


@dataclass(frozen=True)
class IdiomItem:
    """Represents a native English idiom, phrasal verb, or colloquial expression found in the passage."""

    expr: str
    meaning: str
    usage: str = ""


@dataclass(frozen=True)
class ComplexSentenceItem:
    """Represents a deep Chinese structural breakdown of a long or nested English sentence."""

    sentence: str
    skeleton: str
    layers: tuple[str, ...] = ()
    key_points: tuple[str, ...] = ()


SYNTAX_ROLE_COLORS: dict[str, str] = {
    "主语": "#2563EB",
    "谓语": "#DC2626",
    "系动词": "#DC2626",
    "助动词": "#DC2626",
    "宾语": "#D97706",
    "表语": "#7C3AED",
    "补语": "#7C3AED",
    "定语": "#0891B2",
    "状语": "#059669",
    "从句": "#DB2777",
    "定语从句": "#DB2777",
    "状语从句": "#DB2777",
    "宾语从句": "#DB2777",
    "表语从句": "#DB2777",
    "连词": "#64748B",
    "引导词": "#64748B",
}


def resolve_syntax_role_color(role: str) -> str:
    """Map a Chinese grammatical role label to its distinct underline color."""
    cleaned = role.strip()
    if cleaned in SYNTAX_ROLE_COLORS:
        return SYNTAX_ROLE_COLORS[cleaned]
    for key, color in SYNTAX_ROLE_COLORS.items():
        if key in cleaned:
            return color
    return "#475569"


def _offline_split_sentences(text: str) -> list[str]:
    """Pure-Python offline sentence splitter fallback (zero network, zero PyTorch overhead)."""
    if not text or not text.strip():
        return []
    parts = re.split(r"(?<=[。！？.!?\n])\s*", text)
    cleaned = [p for p in parts if p.strip()]
    return cleaned or [text]


def _patch_argos_strictly_offline() -> None:
    """Prevent Argos Translate's StanzaSentencizer from phoning home and ensure PyTorch 2.6+ compatibility."""
    # PyTorch 2.6+ defaults torch.load(weights_only=True), which blocks Argos/Stanza legacy .pt checkpoints
    os.environ.setdefault("TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD", "1")
    try:
        import argostranslate.sbd as argos_sbd
        import argostranslate.settings as argos_settings
    except Exception:
        return

    if getattr(argos_sbd.StanzaSentencizer, "_agy_offline_patched", False):
        return

    def _offline_lazy_pipeline(self):
        if self.stanza_pipeline is None:
            import stanza

            self.stanza_pipeline = stanza.Pipeline(
                lang=self.stanza_lang_code,
                dir=str(self.pkg.package_path / "stanza"),
                processors="tokenize",
                use_gpu=argos_settings.device == "cuda",
                logging_level="WARNING",
                download_method=None,
            )
        return self.stanza_pipeline

    def _offline_stanza_split(self, text: str) -> list[str]:
        # Single words / short phrases never need heavy Stanza sentence splitting
        if len(text) <= 80 and "\n" not in text:
            return _offline_split_sentences(text)
        try:
            doc = self.lazy_pipeline()(text)
            sents = [sent.text for sent in doc.sentences if sent.text.strip()]
            return sents or _offline_split_sentences(text)
        except Exception:
            return _offline_split_sentences(text)

    argos_sbd.StanzaSentencizer.lazy_pipeline = _offline_lazy_pipeline
    argos_sbd.StanzaSentencizer.split_sentences = _offline_stanza_split
    argos_sbd.StanzaSentencizer._agy_offline_patched = True


class ArgosOfflineEngine:
    """Lazily loads Argos Translate only when Scheme A or inline CJK repair is invoked."""

    _lock = threading.Lock()
    _initialized = False
    _installed_dir_checked: Optional[Path] = None
    _translation_cache: dict[tuple[str, str], object] = {}

    @classmethod
    def resolve_model_dir(cls, config: AppConfig) -> Path:
        raw = Path(config.argos_model_dir)
        if not raw.is_absolute():
            raw = APP_ROOT / raw
        return raw

    @classmethod
    def _ensure_loaded(cls, config: AppConfig):
        with cls._lock:
            os.environ.setdefault("TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD", "1")
            try:
                import argostranslate.package as argos_pkg
                import argostranslate.translate as argos_translate
            except ImportError as exc:
                raise RuntimeError(
                    "尚未安装离线机翻库 argostranslate。\n"
                    "请在 translation 环境中运行：pip install argostranslate\n"
                    "并将下载的 .argosmodel 语言包放入 models/argos 目录。"
                ) from exc

            _patch_argos_strictly_offline()

            model_dir = cls.resolve_model_dir(config)
            if cls._installed_dir_checked != model_dir:
                # Only unzip .argosmodel archives if zh/en are not already installed
                existing_codes = {
                    lang.code.split("_")[0] for lang in argos_translate.get_installed_languages()
                }
                if not ({"zh", "en"} <= existing_codes):
                    model_dir.mkdir(parents=True, exist_ok=True)
                    for model_file in sorted(model_dir.glob("*.argosmodel")):
                        try:
                            argos_pkg.install_from_path(str(model_file))
                        except Exception:
                            # Already installed or invalid archive; continue checking installed languages
                            pass
                    cls._translation_cache.clear()
                cls._installed_dir_checked = model_dir

            cls._initialized = True
            return argos_translate

    @classmethod
    def translate(cls, text: str, from_code: str, to_code: str, config: AppConfig) -> str:
        """Translate text offline using an installed Argos language pair (cached for millisecond latency)."""
        cache_key = (from_code, to_code)
        translation = cls._translation_cache.get(cache_key)
        if translation is None:
            argos_translate = cls._ensure_loaded(config)
            installed = argos_translate.get_installed_languages()

            src_lang = next((lang for lang in installed if lang.code.startswith(from_code)), None)
            dst_lang = next((lang for lang in installed if lang.code.startswith(to_code)), None)
            if src_lang is None or dst_lang is None:
                model_dir = cls.resolve_model_dir(config)
                raise RuntimeError(
                    f"未检测到 Argos 离线语言包（{from_code} → {to_code}）。\n"
                    f"请将 translate-{from_code}_{to_code}-*.argosmodel 放入目录：\n{model_dir}"
                )

            translation = src_lang.get_translation(dst_lang)
            if translation is None:
                model_dir = cls.resolve_model_dir(config)
                raise RuntimeError(
                    f"已安装语言列表缺少 {from_code} → {to_code} 方向包。\n"
                    f"请确认语言包已放入：{model_dir}"
                )
            cls._translation_cache[cache_key] = translation

        result = translation.translate(text)
        return (result or "").strip()

    @classmethod
    def check_status(cls, config: AppConfig) -> tuple[bool, str]:
        """Inspect Argos availability without heavy translation inference."""
        try:
            argos_translate = cls._ensure_loaded(config)
            installed = argos_translate.get_installed_languages()
            pairs: list[str] = []
            for src in installed:
                for trans in getattr(src, "translations_from", []):
                    to_lang = getattr(trans, "to_lang", None)
                    if to_lang is not None:
                        pairs.append(f"{src.code}→{to_lang.code}")
            if pairs:
                return True, f"Argos 就绪，已加载语言方向：{', '.join(sorted(set(pairs)))}"
            model_dir = cls.resolve_model_dir(config)
            return False, f"已安装 argostranslate，但未检测到语言包。请将 .argosmodel 放入：{model_dir}"
        except Exception as exc:
            return False, str(exc)


def _is_word_boundary(text: str, start: int, end: int) -> bool:
    """Prevent matching 'at' inside 'that' when aligning extracted English spans."""
    if start > 0 and text[start - 1].isalnum() and text[start].isalnum():
        return False
    if end < len(text) and text[end - 1].isalnum() and text[end].isalnum():
        return False
    return True


_ENGLISH_STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "to", "of", "in", "on", "at", "by", "for", "with", "as", "from", "into",
    "and", "or", "but", "not", "no", "nor", "so", "if", "then", "than",
    "it", "its", "this", "that", "these", "those", "he", "she", "we", "they",
    "you", "your", "my", "our", "their", "his", "her", "me", "us", "them",
    "do", "does", "did", "can", "could", "will", "would", "shall", "should",
    "may", "might", "must", "have", "has", "had",
}


def fallback_extract_english_spans(full_text: str) -> list[TextSpan]:
    """Deterministic fallback extracting meaningful English content words when LLM JSON fails."""
    spans: list[TextSpan] = []
    for m in re.finditer(r"[A-Za-z][A-Za-z0-9'-]*", full_text):
        word = m.group(0)
        if len(word) < 3 or word.lower() in _ENGLISH_STOPWORDS:
            continue
        spans.append(TextSpan(start=m.start(), end=m.end(), text=word, kind="word"))
    return spans


def _extract_candidate_items(raw_model_output: str) -> list[tuple[str, str]]:
    """Parse flexible LLM outputs (JSON array, JSON dict with phrases/words, string array, or lines)."""
    cleaned = raw_model_output.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)

    candidates: list[tuple[str, str]] = []

    # 1. Try parsing JSON array or JSON object
    parsed = None
    for open_ch, close_ch in (("[", "]"), ("{", "}")):
        s_idx = cleaned.find(open_ch)
        e_idx = cleaned.rfind(close_ch)
        if s_idx != -1 and e_idx > s_idx:
            try:
                parsed = json.loads(cleaned[s_idx : e_idx + 1])
                break
            except json.JSONDecodeError:
                continue

    if isinstance(parsed, dict):
        # Support {"phrases": [...], "words": [...]} or {"items": [...]}
        if isinstance(parsed.get("items"), list):
            parsed = parsed["items"]
        else:
            for key, default_kind in (("phrases", "phrase"), ("words", "word")):
                val = parsed.get(key)
                if isinstance(val, list):
                    for entry in val:
                        if isinstance(entry, str) and entry.strip():
                            candidates.append((entry.strip(), default_kind))
                        elif isinstance(entry, dict):
                            txt = str(entry.get("text") or entry.get("word") or entry.get("phrase") or "").strip()
                            if txt:
                                candidates.append((txt, default_kind))
            if candidates:
                return candidates

    if isinstance(parsed, list):
        for entry in parsed:
            if isinstance(entry, str) and entry.strip():
                txt = entry.strip()
                kind = "phrase" if " " in txt else "word"
                candidates.append((txt, kind))
            elif isinstance(entry, dict):
                txt = str(
                    entry.get("text")
                    or entry.get("phrase")
                    or entry.get("word")
                    or entry.get("span")
                    or entry.get("item")
                    or ""
                ).strip()
                if not txt:
                    continue
                kind = str(entry.get("type") or entry.get("kind") or "").strip().lower()
                if kind not in ("word", "phrase"):
                    kind = "phrase" if " " in txt else "word"
                candidates.append((txt, kind))
        if candidates:
            return candidates

    # 2. Fallback: plain line format such as "phrase: dropdown menu" or "word: floating"
    for line in cleaned.splitlines():
        m = re.match(r"^\s*(?:[-*•\d.]+\s*)?(phrase|word)\s*[:：]\s*(.+?)\s*$", line, flags=re.IGNORECASE)
        if m:
            kind = m.group(1).lower()
            txt = m.group(2).strip(" \"'「」`")
            if txt:
                candidates.append((txt, kind))

    return candidates


def align_spans_to_text(full_text: str, raw_model_output: str) -> list[TextSpan]:
    """Parse flexible word/phrase items from an LLM and map them onto exact character spans."""
    if not full_text.strip() or not raw_model_output.strip():
        return []

    raw_items = _extract_candidate_items(raw_model_output)
    if not raw_items:
        return []

    lower_full = full_text.lower()
    spans: list[TextSpan] = []
    occupied: list[tuple[int, int]] = []
    search_cursor = 0

    for snippet, kind in raw_items:
        if not snippet or len(snippet) > len(full_text):
            continue
        if " " not in snippet and "-" not in snippet:
            kind = "word"
            if snippet.lower() in _ENGLISH_STOPWORDS:
                continue

        idx = _find_valid_span(full_text, lower_full, snippet, search_cursor, occupied)
        if idx is None and search_cursor > 0:
            idx = _find_valid_span(full_text, lower_full, snippet, 0, occupied)
        if idx is None:
            continue

        s_pos, e_pos = idx
        spans.append(TextSpan(start=s_pos, end=e_pos, text=full_text[s_pos:e_pos], kind=kind))
        occupied.append((s_pos, e_pos))
        if e_pos > search_cursor:
            search_cursor = e_pos

    spans.sort(key=lambda sp: sp.start)
    return spans


def _find_valid_span(
    full_text: str,
    lower_full: str,
    snippet: str,
    start_from: int,
    occupied: list[tuple[int, int]],
) -> Optional[tuple[int, int]]:
    lower_snippet = snippet.lower()
    pos = start_from
    while pos < len(full_text):
        found = full_text.find(snippet, pos)
        if found == -1:
            found = lower_full.find(lower_snippet, pos)
        if found == -1:
            return None

        end = found + len(snippet)
        overlaps = any(not (end <= o_start or found >= o_end) for o_start, o_end in occupied)
        if not overlaps and _is_word_boundary(full_text, found, end):
            return (found, end)
        pos = found + 1
    return None


def parse_syntax_analysis(
    english_text: str,
    raw_model_output: str,
) -> tuple[list[SyntaxSegment], list[IdiomItem], list[str]]:
    """Parse structured JSON syntax constituents, native idioms/expressions, and grammar notes."""
    if not english_text.strip() or not raw_model_output.strip():
        return [], [], []

    cleaned = raw_model_output.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)

    raw_segments: list[tuple[str, str, str]] = []
    idioms: list[IdiomItem] = []
    notes: list[str] = []

    parsed = None
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        s_idx = cleaned.find(open_ch)
        e_idx = cleaned.rfind(close_ch)
        if s_idx != -1 and e_idx > s_idx:
            try:
                parsed = json.loads(cleaned[s_idx : e_idx + 1])
                break
            except json.JSONDecodeError:
                continue

    if isinstance(parsed, dict):
        seg_list = parsed.get("segments") or parsed.get("parts") or parsed.get("items") or []
        if isinstance(seg_list, list):
            for entry in seg_list:
                if isinstance(entry, dict):
                    txt = str(entry.get("text") or entry.get("span") or "").strip()
                    role = str(entry.get("role") or entry.get("label") or entry.get("type") or "").strip()
                    note = str(entry.get("note") or entry.get("desc") or "").strip()
                    if txt and role:
                        raw_segments.append((txt, role, note))

        raw_idioms = parsed.get("idioms") or parsed.get("expressions") or parsed.get("collocations") or []
        if isinstance(raw_idioms, list):
            for entry in raw_idioms:
                if isinstance(entry, dict):
                    expr = str(entry.get("expr") or entry.get("text") or entry.get("phrase") or "").strip()
                    meaning = str(entry.get("meaning") or entry.get("zh") or entry.get("desc") or "").strip()
                    usage = str(entry.get("usage") or entry.get("note") or "").strip()
                    if expr and meaning:
                        idioms.append(IdiomItem(expr=expr, meaning=meaning, usage=usage))
                elif isinstance(entry, str) and entry.strip():
                    idioms.append(IdiomItem(expr=entry.strip(), meaning="", usage=""))

        raw_notes = parsed.get("notes") or parsed.get("points") or parsed.get("grammar") or []
        if isinstance(raw_notes, list):
            notes = [str(n).strip() for n in raw_notes if str(n).strip()]
        elif isinstance(raw_notes, str) and raw_notes.strip():
            notes = [ln.strip() for ln in raw_notes.splitlines() if ln.strip()]
    elif isinstance(parsed, list):
        for entry in parsed:
            if isinstance(entry, dict):
                txt = str(entry.get("text") or "").strip()
                role = str(entry.get("role") or entry.get("label") or "").strip()
                note = str(entry.get("note") or "").strip()
                if txt and role:
                    raw_segments.append((txt, role, note))

    # Regex recovery if model returned slightly truncated/broken JSON
    if not raw_segments:
        for m in re.finditer(
            r'"text"\s*:\s*"([^"]+)"\s*,\s*"role"\s*:\s*"([^"]+)"(?:\s*,\s*"note"\s*:\s*"([^"]*)")?',
            cleaned,
        ):
            raw_segments.append((m.group(1).strip(), m.group(2).strip(), (m.group(3) or "").strip()))

    if not idioms:
        for m in re.finditer(
            r'"expr"\s*:\s*"([^"]+)"\s*,\s*"meaning"\s*:\s*"([^"]+)"(?:\s*,\s*"usage"\s*:\s*"([^"]*)")?',
            cleaned,
        ):
            idioms.append(IdiomItem(expr=m.group(1).strip(), meaning=m.group(2).strip(), usage=(m.group(3) or "").strip()))

    lower_full = english_text.lower()
    aligned: list[SyntaxSegment] = []
    occupied: list[tuple[int, int]] = []
    search_cursor = 0

    for snippet, role, note in raw_segments:
        if not snippet or len(snippet) > len(english_text):
            continue
        idx = _find_valid_span(english_text, lower_full, snippet, search_cursor, occupied)
        if idx is None and search_cursor > 0:
            idx = _find_valid_span(english_text, lower_full, snippet, 0, occupied)
        if idx is None:
            continue
        s_pos, e_pos = idx
        short_role = role[:6]
        aligned.append(
            SyntaxSegment(
                start=s_pos,
                end=e_pos,
                text=english_text[s_pos:e_pos],
                role=short_role,
                color=resolve_syntax_role_color(short_role),
                note=note,
            )
        )
        occupied.append((s_pos, e_pos))
        if e_pos > search_cursor:
            search_cursor = e_pos

    aligned.sort(key=lambda seg: seg.start)
    return aligned, idioms[:6], notes[:4]


def _to_str_tuple(raw_val: object, limit: int = 4) -> tuple[str, ...]:
    if isinstance(raw_val, list):
        items = [str(x).strip() for x in raw_val if str(x).strip()]
        return tuple(items[:limit])
    if isinstance(raw_val, str) and raw_val.strip():
        items = [ln.strip().lstrip("•-–— ") for ln in raw_val.splitlines() if ln.strip()]
        return tuple(items[:limit])
    return ()


def parse_enrichment_analysis(
    english_text: str,
    raw_model_output: str,
) -> tuple[list[ComplexSentenceItem], list[IdiomItem], list[str]]:
    """Parse AI enrichment JSON: complex sentence breakdowns, native idioms, and concise grammar notes."""
    if not raw_model_output or not raw_model_output.strip():
        return [], [], []

    cleaned = raw_model_output.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)

    parsed = None
    s_idx = cleaned.find("{")
    e_idx = cleaned.rfind("}")
    if s_idx != -1 and e_idx > s_idx:
        try:
            parsed = json.loads(cleaned[s_idx : e_idx + 1])
        except json.JSONDecodeError:
            parsed = None

    complex_items: list[ComplexSentenceItem] = []
    if isinstance(parsed, dict):
        raw_complex = (
            parsed.get("complex_sentences")
            or parsed.get("long_sentences")
            or parsed.get("sentences")
            or []
        )
        if isinstance(raw_complex, list):
            for entry in raw_complex:
                if not isinstance(entry, dict):
                    continue
                sent = str(entry.get("sentence") or entry.get("text") or "").strip()
                skeleton = str(entry.get("skeleton") or entry.get("core") or entry.get("trunk") or "").strip()
                layers = _to_str_tuple(entry.get("layers") or entry.get("breakdown") or entry.get("modifiers"), 5)
                key_points = _to_str_tuple(entry.get("key_points") or entry.get("points") or entry.get("grammar"), 3)
                if skeleton or layers or key_points:
                    complex_items.append(
                        ComplexSentenceItem(
                            sentence=sent,
                            skeleton=skeleton,
                            layers=layers,
                            key_points=key_points,
                        )
                    )

    # Reuse battle-tested idiom & note parser (with regex fallback)
    _, idioms, notes = parse_syntax_analysis(english_text, raw_model_output)
    return complex_items[:4], idioms[:6], notes[:3]
