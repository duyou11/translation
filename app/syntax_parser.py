"""Local offline English syntactic constituent parser backed by spaCy Dependency Parsing.

Converts spaCy's ClearNLP/Universal-Dependencies parse tree into clean, non-overlapping
Chinese syntactic constituent blocks (主语 / 谓语 / 系动词 / 宾语 / 表语 / 补语 / 定语 / 状语 /
定语从句 / 状语从句 / 宾语从句 / 连词) with exact character offsets and concise Chinese notes.
"""

from __future__ import annotations

import threading
import warnings
from typing import Any

from app.offline_engine import SyntaxSegment, TextSpan, resolve_syntax_role_color

_LINKING_LEMMAS = {
    "be",
    "become",
    "seem",
    "appear",
    "remain",
    "feel",
    "look",
    "sound",
    "smell",
    "taste",
    "stay",
    "prove",
    "grow",
    "turn",
}

_ADVCL_MARK_NOTES: dict[str, str] = {
    "if": "条件状语从句",
    "unless": "条件状语从句（除非）",
    "whether": "条件/让步状语从句",
    "when": "时间状语从句",
    "while": "时间/对比状语从句",
    "as": "时间/原因/方式状语从句",
    "before": "时间状语从句",
    "after": "时间状语从句",
    "until": "时间状语从句",
    "till": "时间状语从句",
    "since": "时间/原因状语从句",
    "once": "时间状语从句",
    "because": "原因状语从句",
    "although": "让步状语从句",
    "though": "让步状语从句",
    "even": "让步状语从句",
    "whereas": "对比状语从句",
    "so": "目的/结果状语从句",
    "that": "结果/目的状语从句",
    "than": "比较状语从句",
}

# Post-modifiers detached from a noun phrase so learners see [主语/宾语/表语] + [定语/定语从句] clearly
_DETACHED_NOUN_MODS = {"relcl", "acl", "appos"}


class SpacySyntaxParser:
    """Thread-safe lazy singleton wrapper around spaCy's local English dependency parser."""

    _lock = threading.Lock()
    _nlp: Any = None
    _loaded_model_name: str = ""
    _load_attempted = False

    @classmethod
    def is_available(cls) -> bool:
        return cls._get_nlp() is not None

    @classmethod
    def model_name(cls) -> str:
        cls._get_nlp()
        return cls._loaded_model_name

    @classmethod
    def _get_nlp(cls) -> Any:
        if cls._nlp is not None:
            return cls._nlp
        with cls._lock:
            if cls._nlp is not None:
                return cls._nlp
            if cls._load_attempted:
                return None
            cls._load_attempted = True
            try:
                import spacy
            except ImportError:
                return None

            # Disable NER for extra speed (~2x faster) while keeping tagger, parser & lemmatizer
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                for candidate in ("en_core_web_md", "en_core_web_lg", "en_core_web_sm"):
                    try:
                        cls._nlp = spacy.load(candidate, disable=["ner"])
                        cls._loaded_model_name = candidate
                        return cls._nlp
                    except Exception:
                        continue
            return None

    @classmethod
    def parse(cls, english_text: str) -> list[SyntaxSegment]:
        """Parse an English sentence or paragraph into non-overlapping SyntaxSegment items."""
        cleaned = english_text.strip()
        if not cleaned:
            return []

        nlp = cls._get_nlp()
        if nlp is None:
            return []

        doc = nlp(cleaned)
        raw_spans: list[tuple[int, int, str, str]] = []  # (start_char, end_char, role, note)

        for sent in doc.sents:
            cls._extract_sentence(sent, raw_spans)

        return cls._finalize_segments(cleaned, raw_spans)

    @classmethod
    def build_llm_structure_hint(cls, segments: list[SyntaxSegment]) -> str:
        """Summarize parsed constituents into a compact Chinese hint for Ollama commentary."""
        if not segments:
            return ""
        parts: list[str] = []
        for seg in segments[:24]:
            note_suffix = f"({seg.note})" if seg.note else ""
            parts.append(f"[{seg.role}{note_suffix}] {seg.text}")
        return " | ".join(parts)

    @classmethod
    def build_detailed_syntax_hint(cls, english_text: str) -> str:
        """Build a multi-level dependency X-ray per sentence to guide accurate AI long-sentence analysis."""
        cleaned = english_text.strip()
        if not cleaned:
            return ""
        nlp = cls._get_nlp()
        if nlp is None:
            return ""

        doc = nlp(cleaned)
        lines: list[str] = []
        nested_dep_labels = {
            "ccomp": "宾语/表语从句",
            "xcomp": "不定式/分词补语",
            "advcl": "状语从句/分词或不定式状语",
            "relcl": "定语从句",
            "acl": "分词/不定式后置定语",
            "csubj": "主语从句/动名词作主语",
            "csubjpass": "主语从句(被动)",
            "pcomp": "介词宾语从句",
            "appos": "同位语",
        }

        for idx, sent in enumerate(doc.sents, start=1):
            sent_text = sent.text.strip()
            if not sent_text:
                continue
            words = [t for t in sent if not cls._is_ignored_token(t)]
            nested_notes: list[str] = []
            for tok in sent:
                if tok.dep_ in nested_dep_labels:
                    sub_toks = [t for t in tok.subtree if not cls._is_ignored_token(t)]
                    if len(sub_toks) >= 2:
                        s_c, e_c = cls._token_list_char_span(sub_toks)
                        snippet = cleaned[s_c:e_c].strip()
                        if len(snippet) > 70:
                            snippet = snippet[:70] + "…"
                        head_info = f" -> 修饰/隶属 '{tok.head.text}'" if tok.head is not tok else ""
                        nested_notes.append(f"{nested_dep_labels[tok.dep_]}: \"{snippet}\"{head_info}")

            # Detect question inversion (aux before subject)
            root = sent.root
            if root is not None:
                aux_children = [c for c in root.children if c.dep_ in ("aux", "auxpass") and c.i < root.i]
                subj_children = [c for c in root.children if c.dep_ in ("nsubj", "nsubjpass", "csubj", "expl")]
                if aux_children and subj_children:
                    if min(a.i for a in aux_children) < min(s.i for s in subj_children) < root.i:
                        nested_notes.append(
                            f"疑问句倒装: 助动词 '{aux_children[0].text}' 提前至主语前，与 '{root.text}' 构成谓语"
                        )

            complexity = "复杂/长句" if (len(words) >= 10 or (len(words) >= 7 and len(nested_notes) >= 1)) else "简单短句"
            line = f"S{idx} ({complexity}, {len(words)}词): {sent_text}"
            if nested_notes:
                line += "\n  内部嵌套线索: " + "；".join(nested_notes[:6])
            lines.append(line)

        return "\n".join(lines[:8])

    @classmethod
    def extract_phrase_spans(
        cls,
        english_text: str,
        rare_words_only: bool = False,
        rare_rank_threshold: int = 7500,
    ) -> list[TextSpan]:
        """Extract clickable English phrases (phrasal verbs, compound nouns) & content words offline via spaCy.

        When rare_words_only=True (used in Live Transcription), high-frequency basic words are
        omitted so only genuine phrases/collocations and less-common/unfamiliar vocabulary are underlined.
        """
        if not english_text.strip():
            return []

        nlp = cls._get_nlp()
        if nlp is None:
            return []

        def _effective_word_rank(token: Any) -> int:
            if token.is_oov:
                return 10**9
            lemma_lex = nlp.vocab[token.lemma_.lower()]
            r_surf = int(token.rank) if token.rank < 10**9 else 10**9
            r_lem = int(lemma_lex.rank) if (not lemma_lex.is_oov and lemma_lex.rank < 10**9) else r_surf
            return min(r_surf, r_lem)

        doc = nlp(english_text)
        candidates: list[tuple[int, int, str]] = []  # (start_char, end_char, kind)
        used_token_indices: set[int] = set()

        # 1. Phrasal verbs (verb + prt, optionally + trailing prep like "get rid of")
        for tok in doc:
            if tok.pos_ == "VERB" and tok.i not in used_token_indices:
                prt_children = [c for c in tok.children if c.dep_ == "prt" and c.i > tok.i and c.i - tok.i <= 2]
                if prt_children:
                    end_tok = max(prt_children, key=lambda t: t.i)
                    # Include immediate following preposition if part of 3-word phrasal verb (e.g., "look forward to")
                    if end_tok.i + 1 < len(doc) and doc[end_tok.i + 1].dep_ == "prep":
                        end_tok = doc[end_tok.i + 1]
                    span_toks = [doc[i] for i in range(tok.i, end_tok.i + 1)]
                    if all(not t.is_punct and not t.is_space for t in span_toks):
                        candidates.append((tok.idx, end_tok.idx + len(end_tok.text), "phrase"))
                        used_token_indices.update(t.i for t in span_toks)

        # 2. Compound nouns & tight adjective-noun / proper-noun terms (2~3 words, skipping leading determiners)
        for chunk in doc.noun_chunks:
            toks = [t for t in chunk if not t.is_punct and not t.is_space]
            # Strip leading determiners/pronouns/possessives ("the", "a", "my", "those", "this")
            while toks and (toks[0].pos_ in ("DET", "PRON") or toks[0].dep_ in ("det", "poss")):
                toks.pop(0)
            if 2 <= len(toks) <= 3 and all(t.i not in used_token_indices for t in toks):
                # Keep cohesive compound/term phrases (compounds, proper nouns, or adj+noun)
                has_compound_or_propn = any(t.dep_ == "compound" or t.pos_ == "PROPN" for t in toks)
                all_content = all(t.pos_ in ("NOUN", "PROPN", "ADJ") for t in toks)
                if has_compound_or_propn or (len(toks) == 2 and all_content):
                    # In rare_words_only mode, skip trivial everyday adj+noun pairs like "last week"
                    if rare_words_only and not has_compound_or_propn:
                        if max(_effective_word_rank(t) for t in toks) < 1200:
                            continue
                    s_c = toks[0].idx
                    e_c = toks[-1].idx + len(toks[-1].text)
                    candidates.append((s_c, e_c, "phrase"))
                    used_token_indices.update(t.i for t in toks)

        # 3. Remaining meaningful standalone content words (NOUN / PROPN / VERB / ADJ / ADV)
        for tok in doc:
            if tok.i in used_token_indices or tok.is_punct or tok.is_space:
                continue
            if tok.pos_ not in ("NOUN", "PROPN", "VERB", "ADJ", "ADV"):
                continue
            if tok.is_stop or len(tok.text) < 3 or not any(ch.isalpha() for ch in tok.text):
                continue
            if rare_words_only:
                if len(tok.text) < 4:
                    continue
                if _effective_word_rank(tok) < rare_rank_threshold:
                    continue
            candidates.append((tok.idx, tok.idx + len(tok.text), "word"))
            used_token_indices.add(tok.i)

        # Sort left-to-right and guarantee strictly non-overlapping spans
        candidates.sort(key=lambda item: (item[0], -(item[1] - item[0])))
        spans: list[TextSpan] = []
        last_end = 0
        for s_c, e_c, kind in candidates:
            if s_c < last_end or s_c >= e_c:
                continue
            snippet = english_text[s_c:e_c]
            if snippet.strip():
                spans.append(TextSpan(start=s_c, end=e_c, text=snippet, kind=kind))
                last_end = e_c
        return spans

    # ------------------------------------------------------------------
    # Recursive clause & constituent extraction
    # ------------------------------------------------------------------
    @classmethod
    def _extract_sentence(cls, sent: Any, out: list[tuple[int, int, str, str]]) -> None:
        root = sent.root
        if root is None:
            return

        # Verbal / clausal root (normal English sentence)
        if root.pos_ in ("VERB", "AUX") or any(
            c.dep_ in ("nsubj", "nsubjpass", "csubj", "dobj", "attr", "acomp", "aux", "auxpass", "cop")
            for c in root.children
        ):
            cls._extract_clause(root, out, is_main=True)
            return

        # Nominal / fragment heading (e.g. "Visualized Sentence Structure Annotations")
        non_punct = [t for t in sent if not cls._is_ignored_token(t)]
        if not non_punct:
            return
        start_c, end_c = cls._token_list_char_span(non_punct)
        if start_c < end_c:
            out.append((start_c, end_c, "主语", "名词性短语/标题成分"))

    @classmethod
    def _extract_clause(
        cls,
        verb: Any,
        out: list[tuple[int, int, str, str]],
        is_main: bool = True,
    ) -> None:
        """Decompose a verbal clause into its core syntactic constituents."""
        children = list(verb.children)

        # 1. Detect whether this verb acts as a copula / linking verb (e.g., "is a setup header", "Is it that...")
        has_predicative = any(c.dep_ in ("attr", "acomp") for c in children)
        has_clausal_predicative = verb.lemma_.lower() == "be" and any(c.dep_ == "ccomp" for c in children)
        has_direct_obj = any(c.dep_ == "dobj" for c in children)
        is_linking = (
            (verb.lemma_.lower() in _LINKING_LEMMAS or verb.pos_ == "AUX")
            and (has_predicative or has_clausal_predicative)
            and not has_direct_obj
        )

        # 2. Assemble the verb group (aux, auxpass, neg, prt + the verb itself)
        verb_tokens = [verb]
        for c in children:
            if c.dep_ in ("aux", "auxpass", "neg", "prt"):
                verb_tokens.append(c)

        # Absorb short intervening advmod ONLY when no non-verb subject/constituent sits in between
        # (e.g., absorb "just" in "can just delete", but NEVER swallow the subject in "Would [just entering...] fix")
        verb_tokens.sort(key=lambda t: t.i)
        verb_idx_set = {t.i for t in verb_tokens}
        doc = verb.doc
        absorbed_advs: set[int] = set()
        for c in children:
            if c.dep_ == "advmod":
                sub = [t for t in c.subtree if not cls._is_ignored_token(t)]
                if not sub or len(sub) > 2:
                    continue
                sub_min, sub_max = min(t.i for t in sub), max(t.i for t in sub)
                # Find nearest verb_token strictly before and strictly after this advmod
                left_vt = max((i for i in verb_idx_set if i < sub_min), default=-1)
                right_vt = min((i for i in verb_idx_set if i > sub_max), default=-1)
                if left_vt != -1 and right_vt != -1:
                    sub_idx_set = {t.i for t in sub}
                    only_adv_between = all(
                        idx in sub_idx_set or idx in verb_idx_set or cls._is_ignored_token(doc[idx])
                        for idx in range(left_vt + 1, right_vt)
                    )
                    if only_adv_between:
                        verb_tokens.extend(sub)
                        verb_idx_set.update(sub_idx_set)
                        absorbed_advs.add(c.i)

        # Split verb_tokens into contiguous runs so inverted questions (e.g. "Does [this] [mean]",
        # "Would [just entering the corresponding key] [fix]") never swallow the intervening subject!
        verb_tokens.sort(key=lambda t: t.i)
        verb_runs: list[list[Any]] = []
        for tok in verb_tokens:
            if not verb_runs:
                verb_runs.append([tok])
                continue
            prev_tok = verb_runs[-1][-1]
            has_intervening = any(
                not cls._is_ignored_token(doc[idx]) for idx in range(prev_tok.i + 1, tok.i)
            )
            if has_intervening:
                verb_runs.append([tok])
            else:
                verb_runs[-1].append(tok)

        verb_role = "系动词" if is_linking else "谓语"
        verb_note = cls._describe_verb_group(verb, verb_tokens, is_linking)
        if len(verb_runs) == 1:
            v_start, v_end = cls._token_list_char_span(verb_runs[0])
            if v_start < v_end:
                out.append((v_start, v_end, verb_role, verb_note))
        else:
            for run in verb_runs:
                r_start, r_end = cls._token_list_char_span(run)
                if r_start >= r_end:
                    continue
                if any(t.i == verb.i for t in run):
                    out.append((r_start, r_end, verb_role, verb_note))
                else:
                    out.append((r_start, r_end, "助动词", f"疑问句/倒装助动词，与 {verb.text} 共同构成谓语"))

        # 3. Walk direct dependents of the verb
        for child in children:
            if cls._is_ignored_token(child):
                continue
            dep = child.dep_

            # Already included in the verb group
            if dep in ("aux", "auxpass", "neg", "prt") or child.i in absorbed_advs:
                continue

            # Coordinating conjunctions between clauses (and / but / or / so / yet)
            if dep == "cc":
                cls._emit_single_token(child, "连词", f"连接并列成分", out)
                continue

            # Subordinating marker if present on clause root
            if dep == "mark":
                cls._emit_single_token(child, "引导词", "从句引导词", out)
                continue

            # Coordinated clause / parallel predicate -> recursively decompose!
            if dep == "conj" and (
                child.pos_ in ("VERB", "AUX")
                or any(gc.dep_ in ("nsubj", "nsubjpass", "dobj", "attr", "acomp", "aux") for gc in child.children)
            ):
                cls._extract_clause(child, out, is_main=is_main)
                continue

            # Subjects
            if dep in ("nsubj", "nsubjpass", "expl"):
                note = "被动语态主语" if dep == "nsubjpass" else ("形式主语" if dep == "expl" else "")
                cls._emit_noun_phrase_with_detached_mods(child, "主语", note, out)
                continue

            if dep in ("csubj", "csubjpass"):
                cls._emit_subtree(child, "主语", "主语从句/非谓语作主语", out)
                continue

            # Direct & indirect objects
            if dep in ("dobj", "dative"):
                note = "间接宾语" if dep == "dative" else ""
                cls._emit_noun_phrase_with_detached_mods(child, "宾语", note, out)
                continue

            # Predicative complement after linking verb (attr / acomp)
            if dep in ("attr", "acomp"):
                cls._emit_noun_phrase_with_detached_mods(child, "表语", f"说明主语状态/身份", out)
                continue

            # Object complement (oprd)
            if dep == "oprd":
                cls._emit_noun_phrase_with_detached_mods(child, "补语", "宾语补足语", out)
                continue

            # Clausal complement (ccomp) -> 宾语从句 / 表语从句
            if dep == "ccomp":
                role = "表语从句" if is_linking else "宾语从句"
                note = "表语从句，说明主语的具体原因/内容" if is_linking else f"作动词 {verb.text} 的宾语从句"
                cls._emit_subtree(child, role, note, out)
                continue

            # Open clausal complement (xcomp) -> infinitive / participial complement
            if dep == "xcomp":
                has_to = any(gc.dep_ == "aux" and gc.lower_ == "to" for gc in child.children)
                if is_linking:
                    note = "不定式短语作表语" if has_to else "作表语补足成分"
                    cls._emit_subtree(child, "表语", note, out)
                elif has_direct_obj:
                    note = "不定式短语作宾语补足语" if has_to else "作宾语补足语"
                    cls._emit_subtree(child, "补语", note, out)
                else:
                    note = f"不定式短语作 {verb.text} 的宾语" if has_to else f"补足动词 {verb.text}"
                    cls._emit_subtree(child, "宾语", note, out)
                continue

            # Adverbial clauses (if/when/because/although..., to-infinitive purpose, participial)
            if dep == "advcl":
                # If a leading finite clause without 'mark' is followed by ':', treat as standalone clause
                if cls._is_colon_intro_clause(child, verb):
                    cls._extract_clause(child, out, is_main=True)
                else:
                    cls._emit_advcl_with_splits(child, verb, out)
                continue

            # Prepositional phrases / passive agents modifying the verb
            if dep in ("prep", "agent"):
                if dep == "agent":
                    cls._emit_subtree(child, "状语", "被动语态动作执行者（by 短语）", out)
                else:
                    cls._emit_prep_phrase(child, "状语", f"介词短语作状语，修饰 {verb.text}", out)
                continue

            # Adverbs & noun-phrase adverbials
            if dep in ("advmod", "npadvmod", "intj"):
                # Discourse connector 'so' joining clauses (e.g. "..., so the data can't be retrieved")
                if dep == "advmod" and child.lower_ == "so" and child.i > 0 and doc[child.i - 1].text == ",":
                    cls._emit_single_token(child, "连词", "结果连词，连接因果分句", out)
                    continue
                note = f"修饰 {verb.text}" if dep != "intj" else "感叹/话语标记"
                cls._emit_subtree(child, "状语", note, out)
                continue

            # Parataxis / independent verb after dash or colon (e.g. "...—feel free to...")
            if dep in ("parataxis", "dep"):
                if child.pos_ in ("VERB", "AUX") or any(
                    gc.dep_ in ("nsubj", "nsubjpass", "dobj", "attr", "acomp") for gc in child.children
                ):
                    cls._extract_clause(child, out, is_main=True)
                else:
                    cls._emit_subtree(child, "从句", "并列插入分句", out)
                continue

            # Other noun modifiers or residual dependents
            if dep in ("relcl", "acl"):
                role = "定语从句" if dep == "relcl" else "定语"
                cls._emit_subtree(child, role, f"修饰 {verb.text}", out)
                continue

            # Catch-all for rare dependencies so meaningful phrases aren't lost
            cls._emit_subtree(child, "状语", f"补充修饰 {verb.text}", out)

    @classmethod
    def _emit_noun_phrase_with_detached_mods(
        cls,
        head: Any,
        role: str,
        note: str,
        out: list[tuple[int, int, str, str]],
    ) -> None:
        """Emit a noun/adj phrase while detaching trailing relative/participial/appositive clauses."""
        detached: list[Any] = []
        excluded_indices: set[int] = set()

        for c in head.children:
            if c.dep_ in _DETACHED_NOUN_MODS and c.i > head.i:
                sub_non_punct = [t for t in c.subtree if not cls._is_ignored_token(t)]
                if len(sub_non_punct) >= 2:
                    detached.append(c)
                    excluded_indices.update(t.i for t in c.subtree)
            elif c.dep_ == "xcomp" and c.i > head.i and head.pos_ == "ADJ":
                # Detach trailing infinitive complement of predicative adjectives (e.g. "free [to get rid of it]")
                sub_non_punct = [t for t in c.subtree if not cls._is_ignored_token(t)]
                if len(sub_non_punct) >= 2:
                    detached.append(c)
                    excluded_indices.update(t.i for t in c.subtree)
            elif c.dep_ == "prep" and c.i > head.i:
                # Detach long trailing prepositional post-modifiers (>= 4 words or containing a clause)
                sub_non_punct = [t for t in c.subtree if not cls._is_ignored_token(t)]
                has_clause = any(t.dep_ in ("pcomp", "relcl", "acl", "ccomp", "advcl") for t in c.subtree)
                if len(sub_non_punct) >= 4 or has_clause:
                    detached.append(c)
                    excluded_indices.update(t.i for t in c.subtree)

        core_tokens = [
            t for t in head.subtree if (t.i not in excluded_indices) and not cls._is_ignored_token(t)
        ]
        if core_tokens:
            s_c, e_c = cls._token_list_char_span(core_tokens)
            if s_c < e_c:
                out.append((s_c, e_c, role, note))

        for mod in detached:
            if mod.dep_ == "relcl":
                cls._emit_subtree(mod, "定语从句", f"定语从句，修饰先行词 {head.text}", out)
            elif mod.dep_ == "acl":
                mod_note = cls._describe_acl(mod, head)
                cls._emit_acl_or_prep_modifier(mod, "定语", mod_note, out)
            elif mod.dep_ == "appos":
                cls._emit_subtree(mod, "定语", f"同位语，补充说明 {head.text}", out)
            elif mod.dep_ == "xcomp":
                cls._emit_subtree(mod, "状语", f"不定式短语，补足说明 {head.text}", out)
            elif mod.dep_ == "prep":
                cls._emit_prep_phrase(mod, "定语", f"介词短语作后置定语，修饰 {head.text}", out)

    @classmethod
    def _emit_acl_or_prep_modifier(
        cls,
        mod: Any,
        role: str,
        note: str,
        out: list[tuple[int, int, str, str]],
    ) -> None:
        """Emit an acl modifier; if it ends with a nested pcomp/ccomp clause, split them cleanly."""
        # Example: "pointing to [where you can check those details yourself]"
        nested_clause = None
        for t in mod.subtree:
            if t is not mod and t.dep_ in ("pcomp", "ccomp") and t.i > mod.i:
                sub_words = [x for x in t.subtree if not cls._is_ignored_token(x)]
                if len(sub_words) >= 3:
                    nested_clause = t
                    break

        if nested_clause is not None:
            nested_indices = {t.i for t in nested_clause.subtree}
            head_part = [t for t in mod.subtree if t.i not in nested_indices and not cls._is_ignored_token(t)]
            if head_part:
                s1, e1 = cls._token_list_char_span(head_part)
                if s1 < e1:
                    out.append((s1, e1, role, note))
            nested_head = nested_clause.head.text if nested_clause.head is not None else ""
            nested_note = (
                f"宾语从句，作介词 {nested_head} 的宾语"
                if nested_clause.dep_ == "pcomp"
                else f"作 {nested_head} 的宾语从句"
            )
            cls._emit_subtree(nested_clause, "宾语从句", nested_note, out)
            return

        cls._emit_subtree(mod, role, note, out)

    @classmethod
    def _is_colon_intro_clause(cls, advcl_node: Any, head_verb: Any) -> bool:
        """Detect standalone intro clauses before a colon (e.g., 'What comes next: The second half...')."""
        if advcl_node.i >= head_verb.i:
            return False
        if any(c.dep_ == "mark" for c in advcl_node.children):
            return False
        doc = advcl_node.doc
        sub_end = max(t.i for t in advcl_node.subtree)
        if sub_end + 1 < len(doc) and doc[sub_end + 1].text == ":":
            return True
        return False

    @classmethod
    def _emit_advcl_with_splits(
        cls,
        node: Any,
        head_verb: Any,
        out: list[tuple[int, int, str, str]],
    ) -> None:
        """Emit an adverbial clause, splitting out chained trailing advcl modifiers cleanly."""
        trailing_advcls = [
            c
            for c in node.children
            if c.dep_ == "advcl" and c.i > node.i and len([t for t in c.subtree if not cls._is_ignored_token(t)]) >= 2
        ]
        if not trailing_advcls:
            role, note = cls._classify_advcl(node, head_verb)
            cls._emit_subtree(node, role, note, out)
            return

        excluded: set[int] = set()
        for sub in trailing_advcls:
            excluded.update(t.i for t in sub.subtree)
        core_tokens = [t for t in node.subtree if t.i not in excluded and not cls._is_ignored_token(t)]
        if core_tokens:
            role, note = cls._classify_advcl(node, head_verb)
            s_c, e_c = cls._token_list_char_span(core_tokens)
            if s_c < e_c:
                out.append((s_c, e_c, role, note))

        for sub in trailing_advcls:
            sub_role, sub_note = cls._classify_advcl(sub, node)
            cls._emit_subtree(sub, sub_role, sub_note, out)

    @classmethod
    def _emit_prep_phrase(
        cls,
        prep_tok: Any,
        role: str,
        note: str,
        out: list[tuple[int, int, str, str]],
    ) -> None:
        """Emit a prepositional phrase cleanly without leaving a lone 1-word preposition orphaned."""
        has_pcomp = any(c.dep_ == "pcomp" for c in prep_tok.children)
        if has_pcomp:
            note = f"{note}（含宾语从句）"
        cls._emit_subtree(prep_tok, role, note, out)

    # ------------------------------------------------------------------
    # Grammar note helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _describe_verb_group(verb: Any, verb_tokens: list[Any], is_linking: bool) -> str:
        tags = {t.tag_ for t in verb_tokens}
        lemmas = {t.lemma_.lower() for t in verb_tokens}
        deps = {t.dep_ for t in verb_tokens}

        notes: list[str] = []
        if is_linking:
            if verb.tag_ == "VBD":
                notes.append("一般过去时系动词")
            elif "will" in lemmas or "shall" in lemmas:
                notes.append("一般将来时系动词")
            elif "MD" in tags:
                notes.append("情态动词 + 系动词")
            else:
                notes.append("主系表结构系动词")
        else:
            is_passive = "auxpass" in deps
            if "will" in lemmas or "shall" in lemmas:
                notes.append("一般将来时被动语态" if is_passive else "一般将来时")
            elif "MD" in tags:
                notes.append("情态动词被动语态" if is_passive else "情态动词 + 动词原形")
            elif "have" in lemmas and verb.tag_ == "VBN":
                has_past_have = any(t.lemma_.lower() == "have" and t.tag_ == "VBD" for t in verb_tokens)
                tense = "过去完成时" if has_past_have else "现在完成时"
                notes.append(f"{tense}被动语态" if is_passive else tense)
            elif "be" in lemmas and verb.tag_ == "VBG":
                notes.append("进行时")
            elif is_passive:
                has_past_be = any(t.dep_ == "auxpass" and t.tag_ == "VBD" for t in verb_tokens)
                notes.append("一般过去时被动语态" if has_past_be else "一般现在时被动语态")
            elif verb.tag_ == "VBD":
                notes.append("一般过去时")
            elif verb.tag_ == "VBZ":
                notes.append("一般现在时（第三人称单数）")

        if "neg" in deps:
            notes.append("否定形式")
        return "，".join(notes)

    @staticmethod
    def _classify_advcl(node: Any, head_verb: Any) -> tuple[str, str]:
        marks = [c for c in node.children if c.dep_ == "mark"]
        if marks:
            m_text = marks[0].lower_
            label = _ADVCL_MARK_NOTES.get(m_text, "状语从句")
            return "状语从句", f"{marks[0].text} 引导{label}，修饰 {head_verb.text}"

        has_to = any(c.dep_ == "aux" and c.lower_ == "to" for c in node.children)
        if has_to:
            return "状语", f"不定式短语作目的/结果状语，修饰 {head_verb.text}"

        if node.tag_ == "VBG":
            return "状语", f"现在分词短语作伴随/条件状语，修饰 {head_verb.text}"
        if node.tag_ == "VBN":
            return "状语", f"过去分词短语作状语，修饰 {head_verb.text}"

        return "状语从句", f"修饰主句谓语 {head_verb.text}"

    @staticmethod
    def _describe_acl(node: Any, head_noun: Any) -> str:
        has_to = any(c.dep_ == "aux" and c.lower_ == "to" for c in node.children)
        if has_to:
            return f"不定式短语作后置定语，修饰 {head_noun.text}"
        if node.tag_ == "VBG":
            return f"现在分词短语作后置定语，修饰 {head_noun.text}"
        if node.tag_ == "VBN":
            return f"过去分词短语作后置定语，修饰 {head_noun.text}"
        return f"后置定语，修饰 {head_noun.text}"

    # ------------------------------------------------------------------
    # Low-level token & span utilities
    # ------------------------------------------------------------------
    @staticmethod
    def _is_ignored_token(tok: Any) -> bool:
        return bool(tok.is_punct or tok.is_space or tok.pos_ == "PUNCT")

    @classmethod
    def _token_list_char_span(cls, tokens: list[Any]) -> tuple[int, int]:
        valid = [t for t in tokens if not cls._is_ignored_token(t)]
        if not valid:
            return (0, 0)
        valid.sort(key=lambda t: t.idx)
        return (valid[0].idx, valid[-1].idx + len(valid[-1].text))

    @classmethod
    def _emit_single_token(
        cls,
        tok: Any,
        role: str,
        note: str,
        out: list[tuple[int, int, str, str]],
    ) -> None:
        if cls._is_ignored_token(tok):
            return
        out.append((tok.idx, tok.idx + len(tok.text), role, note))

    @classmethod
    def _emit_subtree(
        cls,
        node: Any,
        role: str,
        note: str,
        out: list[tuple[int, int, str, str]],
    ) -> None:
        tokens = [t for t in node.subtree if not cls._is_ignored_token(t)]
        s_c, e_c = cls._token_list_char_span(tokens)
        if s_c < e_c:
            out.append((s_c, e_c, role, note))

    @staticmethod
    def _finalize_segments(
        english_text: str,
        raw_spans: list[tuple[int, int, str, str]],
    ) -> list[SyntaxSegment]:
        # Sort by start offset ascending; on ties prefer shorter/more specific constituent
        ordered = sorted(raw_spans, key=lambda x: (x[0], x[1] - x[0]))
        final: list[SyntaxSegment] = []
        last_end = 0

        for start, end, role, note in ordered:
            start = max(0, start)
            end = min(len(english_text), end)
            # Trim surrounding whitespace or stray edge punctuation
            while start < end and (english_text[start].isspace() or english_text[start] in ",.;:!?—-"):
                start += 1
            while end > start and (english_text[end - 1].isspace() or english_text[end - 1] in ",.;:!?—-"):
                end -= 1

            if start >= end or start < last_end:
                continue

            snippet = english_text[start:end]
            if not any(ch.isalnum() for ch in snippet):
                continue

            final.append(
                SyntaxSegment(
                    start=start,
                    end=end,
                    text=snippet,
                    role=role,
                    color=resolve_syntax_role_color(role),
                    note=note,
                )
            )
            last_end = end

        return final
