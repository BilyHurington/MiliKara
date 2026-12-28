"""External AI round trip (web chat copy/paste only, no LLM API).

* :func:`build_prompt` – prompt text with current lyrics, line ids, existing
  readings and the exact return format, plus a snapshot identifier.
* :func:`extract_json` – pull the JSON object out of a chat reply.
* :func:`validate_patch` – treat the reply as untrusted data and validate it
  against the *current* document, producing a preview.
* :func:`apply_patch` – apply the valid lines as a reading patch.

The snapshot identity is based on lyrics text and readings only, never on
calibration / offsets, so changing the LRC offset does not block a patch and
a patch can never restore an old offset (it cannot carry times at all).
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable, Optional, Sequence

from ..models import FMT_READING_PATCH, AiRoundtrip, Line, LyricsDoc, ReadingSource, Segment, stable_hash
from .japanese import has_latin, is_kana, is_kana_text, is_kanji, keeps_katakana, letter_name, split_morae, to_hiragana, to_katakana
from .prepare import _assign_surfaces, detect_lang, units_from_spec

MAX_REPLY_CHARS = 2_000_000
PATCH_VERSION = 1
SNAPSHOT_VERSION = 2  # independent of the JSON reply format

_TIME_KEY_RE = re.compile(
    r"^(start|end|begin|time|times|timestamp|timestamps|ms|start_ms|end_ms|offset|offset_ms|duration|"
    r"duration_ms|t|t0|t1|sec|seconds|anchor)$",
    re.I,
)
_TIME_KEY_PART_RE = re.compile(r"(^|_)(start|end|time|timestamp|offset|duration|ms)(_|$)", re.I)
_OMISSION_RE = re.compile(r"^\s*[\(（\[]?\s*(同上|同前|略|repeat|x\s*\d+|×\s*\d+|…+|\.{3,})\s*[\)）\]]?\s*$", re.I)


def line_reading_hash(line: Line, language: str) -> str:
    """Track everything an AI regrouping replaces, including newly locked spans."""
    return stable_hash([language, line.text, line.is_sung, [s.model_dump(mode="json") for s in line.segments]])


def audio_line_fingerprint(line: Line) -> str:
    """Identity of the text spans and readings shown in an audio preview."""
    return stable_hash([line.text, line.voice, line.is_sung,
                        [(s.id, s.surface, s.lang, s.reading, s.reading_source,
                          s.confirmed, s.hidden, s.align_mode, [(u.id, u.reading, u.flags) for u in s.units])
                         for s in line.segments]])


def snapshot_id_for(doc: LyricsDoc, line_ids: Sequence[str]) -> str:
    selected = set(line_ids)
    hashes = {ln.id: line_reading_hash(ln, doc.language) for ln in doc.lines if ln.id in selected}
    return "snap-" + stable_hash([SNAPSHOT_VERSION, doc.language, doc.text_revision(),
                                  doc.reading_revision(), list(line_ids), hashes], 16)


@dataclass
class PromptBundle:
    prompt: str
    snapshot_id: str
    roundtrip: AiRoundtrip


def _is_locked(seg: Segment) -> bool:
    return seg.confirmed or seg.reading_source == "manual"


def _line_payload(line: Line, lang: str, heard_kana: Optional[str] = None) -> dict[str, Any]:
    segs = []
    for s in line.segments:
        item: dict[str, Any] = {"surface": s.surface, "lang": s.lang}
        if s.reading:
            kata = s.katakana and s.lang == "ja"
            item["reading"] = to_katakana(s.reading) if kata else s.reading
            item["units"] = [to_katakana(u.reading) if kata else u.reading for u in s.units]
        if s.hidden:
            item["hidden"] = True
        if _is_locked(s):
            item["locked"] = True
        if s.uncertain:
            item["uncertain"] = True
        segs.append(item)
    out: dict[str, Any] = {"id": line.id, "text": line.text, "lang": detect_lang(line.text, lang), "current_segments": segs}
    if heard_kana:
        out["heard_kana"] = heard_kana
    return out


def build_prompt(doc: LyricsDoc, line_ids: Optional[Sequence[str]] = None, lang: Optional[str] = None,
                 lang_hint: str = "", heard_by_line: Optional[dict[str, str]] = None) -> PromptBundle:
    if line_ids is None:
        lines = doc.sung_lines()
    else:
        wanted = set(line_ids)
        lines = [ln for ln in doc.lines if ln.id in wanted]
    ids = [ln.id for ln in lines]
    snap = snapshot_id_for(doc, ids)
    heard_map = heard_by_line or {}
    lang = lang or doc.language
    payload = [_line_payload(ln, lang, heard_map.get(ln.id)) for ln in lines]
    languages = {lang, *(row["lang"] for row in payload), *(s.lang for ln in lines for s in ln.segments)}
    example = {
        "format": FMT_READING_PATCH,
        "version": PATCH_VERSION,
        "snapshot": snap,
        "lines": [{
            "id": "<行ID>",
            "text": "<与输入完全相同的原文>",
            "segments": [
                {"surface": "君", "reading": "きみ", "units": ["き", "み"], "candidates": [], "uncertain": False},
                {"surface": "と", "reading": "と", "units": ["と"], "candidates": [], "uncertain": False},
            ],
        }],
    }
    if lang in ("zh", "yue"):
        sample = [("我", "ngo"), ("哋", "dei")] if lang == "yue" else [("我", "wo"), ("们", "men")]
        example["lines"][0]["segments"] = [
            {"surface": ch, "reading": syllable, "units": [syllable]} for ch, syllable in sample
        ]
    notes = {
        "ja": "日语片段（ja）：reading 一般使用平假名（外来语也写平假名），units 按拍（mora）切分：拗音（きゃ）合为一拍，促音っ、拨音ん、长音ー各自单独一拍。",
        "zh": "普通话片段（zh）：reading 使用不带声调的拼音，每个汉字一个 unit。",
        "yue": "粤语片段（yue，Cantonese）：reading 使用不带声调的粤拼（Jyutping，如 我＝ngo、香＝hoeng、咗＝zo），"
               "每个汉字一个 unit；粤语的口语字（唔、係、嘅、咗、喺…）按粤语读音注音，不要按普通话读。",
        "en": "English segments (en): reading is the lowercase word, one unit per word.",
    }
    lang_note = "\n".join(note for key, note in notes.items() if key in languages)
    if lang_hint.strip():
        lang_note += f"\n用户补充说明（优先遵守）：{lang_hint.strip()}"
    rules = [
        "原样保留每行的 id、text 和行的顺序；不得增删、合并、拆分或改写任何歌词行。",
        "每行所有 segments 的 surface 按顺序拼接后必须与该行 text 完全一致（包括标点和空格）。",
        "优先按 current_segments 中各片段的 lang 注音，未标注时按行的 lang。不要合并不同语言的词。",
        "units 按实际发音顺序切分，拼接后必须等于 reading。拼音、粤拼用小写字母，不加空格或声调数字。",
        "读音不确定时，uncertain 设为 true，并在 candidates 中给出同一语言的其他可能读音。",
    ]
    if "ja" in languages:
        rules.extend([
            "以下日语规则仅适用于日语片段。",
            "segments 按词切分：汉字词连同它的送假名是一个 segment（好き、始まり、震える、聞いた，不要切成 好／き…），"
            "助词单独成段（に、を、は）；熟字训、当て字等只能整体读的词作为一个 segment（真新＝まっさら，不要拆成 真／新）。"
            "current_segments 的切分只是程序给的参考，可以合并或重新切分（locked 片段除外）。",
            "reading 写实际发音（助词は读作わ时写わ，へ读作え时写え），units 拼接后必须等于 reading。",
            "逐个念出的拉丁字母（如 R O M A N T I C）：每个字母单独一个 segment，reading 写字母名的读法"
            "（R＝あーる、M＝えむ、C＝しー、W＝だぶりゅー），整个字母只算一个 unit（units 为 [\"あーる\"]），不要按拍拆开。"
            "日语歌词里的英文或西文单词按歌里实际的唱法写成假名（now＝なう、friends＝ふれんず；非英语或片假名唱法可写片假名，"
            "如 Magica＝マジカ、étoile＝エトワール），units 照常按拍切分。",
            "歌词本里给汉字另标了读法、并且用片假名写的（当て字，如 宿敵＝ライバル、敬意＝リスペクト、本気＝マジ），"
            "reading 和 units 写成片假名，字幕上会照样用片假名显示；其他读音一律写平假名。",
            "紧跟在词后面的括号（如「宿敵(ライバル)」）：先判断括号里是不是前面那个词的读音。是读音时，读音写在前面那个词上"
            "（歌词本用片假名的照写片假名），括号连同里面的文字单独作为一个 segment，设 \"hidden\": true，不写 reading 和 units"
            "（字幕里不显示，也不算演唱）；括号里是和声、另一句歌词或补充说明时照常注音，不要设 hidden。"
            "括号里的读音即使是方言、琉球语（うちなーぐち）或其他非标准读法（如 くゎっちー、ちゅら），也必须原样采用，"
            "不要改成标准日语发音，不要因读法少见而标 uncertain。",
            "用阿拉伯数字写的数字也要注音，按歌里实际的唱法写成假名（24＝にじゅうよん 或 にじゅうよ，3＝さん，"
            "英语唱法 1＝わん），units 按拍切分；current_segments 里数字的读音只是常见读法，不一定是歌里的唱法。",
            "不要为了表现拖长演唱而新增元音或长音（例如不要把「空」写成そおおら）。",
            "日语不要输出罗马字或音素；模型用的拼写由程序按固定规则生成。",
        ])
    rules.extend([
        "卡拉OK字幕里一行放不下时需要折成两行：歌词行较长（约 18 个字以上）时，在最适合换行的位置（意思和节奏的停顿处），"
        "给从新一行开始的那个 segment 加上 \"wrap\": true（每行最多一处）；短的行不要加。",
        "重复的副歌也必须逐行完整输出，禁止用“同上”“略”“x2”等省略。",
        "不要输出任何时间、时间戳、偏移或时长字段；不要猜测时间。",
        "标记为 locked 的片段是人工确认的读音，请原样照抄，不要修改。",
        "只返回一个 JSON 对象（可放在 ```json 代码块中），不要附加解释。",
    ])
    prompt = (
        "你是日语/中文歌词注音助手。请为下面的歌词逐行标注读音，并按指定 JSON 格式返回。\n"
        "You are a lyrics reading annotator. Annotate readings line by line and return JSON exactly in the format below.\n\n"
        f"{lang_note}\n\n"
        "规则 / Rules:\n" + "\n".join(f"{i + 1}. {r}" for i, r in enumerate(rules)) + "\n\n"
        f"返回格式（snapshot 必须原样填写 \"{snap}\"）/ Return format:\n"
        "```json\n" + json.dumps(example, ensure_ascii=False, indent=2) + "\n```\n\n"
        f"待标注歌词（共 {len(lines)} 行；current_segments 为程序已有的切分和读音，仅供参考：非 locked 部分可以重新切分和修正）/ Lyrics:\n"
        "```json\n" + json.dumps({"snapshot": snap, "lines": payload}, ensure_ascii=False, indent=1) + "\n```\n"
    )
    rt = AiRoundtrip(
        snapshot_id=snap,
        text_revision=doc.text_revision(),
        reading_revision=doc.reading_revision(),
        line_ids=ids,
        prompt=prompt,
        report={"line_hashes": {ln.id: line_reading_hash(ln, doc.language) for ln in lines},
                "line_texts": {ln.id: ln.text for ln in lines}},
    )
    return PromptBundle(prompt=prompt, snapshot_id=snap, roundtrip=rt)


class PatchParseError(ValueError):
    pass


def extract_json(text: str) -> Any:
    """Extract the first JSON object from a chat reply.  Never evaluates code."""
    if text is None:
        raise PatchParseError("回传内容为空")
    if len(text) > MAX_REPLY_CHARS:
        raise PatchParseError(f"回传内容过大（{len(text)} 字符 > {MAX_REPLY_CHARS}）")
    t = text.strip().lstrip("﻿")
    candidates: list[str] = []
    for m in re.finditer(r"```(?:json|JSON)?\s*\n?(.*?)```", t, re.S):
        candidates.append(m.group(1).strip())
    candidates.append(t)
    decoder = json.JSONDecoder()
    last_err: Optional[Exception] = None
    for c in candidates:
        try:
            return json.loads(c)
        except ValueError as e:
            last_err = e
        # scan for the first decodable object starting at a '{'
        for m in re.finditer(r"\{", c):
            try:
                obj, _ = decoder.raw_decode(c, m.start())
                if isinstance(obj, dict):
                    return obj
            except ValueError as e:
                last_err = e
    raise PatchParseError(f"回传中没有找到 JSON 对象：{last_err}")


@dataclass
class SegmentDiff:
    surface: str
    old_reading: Optional[str]
    new_reading: Optional[str]
    old_units: list[str]
    new_units: list[str]
    changed: bool
    locked: bool = False
    katakana: bool = False  # the new reading is shown in katakana
    hidden: bool = False  # brackets holding the reading of the word before them: not shown


@dataclass
class LinePatchResult:
    line_id: str
    status: str  # ok | stale_text | stale_reading | unknown_line | locked_skipped | invalid | duplicate
    reasons: list[str] = field(default_factory=list)
    segments: list[dict] = field(default_factory=list)  # normalized patch segments
    diff: list[SegmentDiff] = field(default_factory=list)

    @property
    def applicable(self) -> bool:
        return self.status == "ok"


@dataclass
class PatchReport:
    ok: bool
    snapshot: Optional[str]
    roundtrip_id: Optional[str]
    errors: list[str] = field(default_factory=list)  # whole-patch errors
    warnings: list[str] = field(default_factory=list)
    lines: list[LinePatchResult] = field(default_factory=list)
    missing_line_ids: list[str] = field(default_factory=list)
    validated_hashes: dict[str, str] = field(default_factory=dict)

    def applicable_ids(self) -> list[str]:
        return [lr.line_id for lr in self.lines if lr.applicable]

    def to_dict(self) -> dict:
        data = asdict(self)
        data.pop("validated_hashes")  # in-memory preconditions, never taken from a reply
        return data


def _find_time_keys(obj: Any, path: str = "") -> list[str]:
    found = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            ks = str(k)
            if _TIME_KEY_RE.match(ks) or _TIME_KEY_PART_RE.search(ks):
                found.append(f"{path}.{ks}" if path else ks)
            found.extend(_find_time_keys(v, f"{path}.{ks}" if path else ks))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found.extend(_find_time_keys(v, f"{path}[{i}]"))
    return found


_PARTICLE_OK = {("は", "わ"), ("へ", "え"), ("を", "お")}


def _kana_reading_ok(surface: str, reading: str) -> Optional[str]:
    """For pure-kana surfaces the reading must match (particle substitutions allowed)."""
    s = [m.text for m in split_morae(surface)]
    r = [m.text for m in split_morae(reading)]
    if len(r) > len(s):
        return f"读音比原文多出拍数（{surface} -> {reading}），疑似为拖长演唱新增元音"
    if len(r) != len(s):
        return f"假名原文与读音拍数不一致（{surface} -> {reading}）"
    for a, b in zip(s, r):
        if a != b and (a, b) not in _PARTICLE_OK and not (a == "ー"):
            return f"假名原文与读音不一致（{surface} -> {reading}）"
    return None


def _romanized(value: str, lang: str) -> str:
    return value.lower().replace("ü", "v") if lang == "zh" else value.lower()


def _validate_segments(line: Line, raw_segs: Any, reasons: list[str], *,
                       lang_hint: str, audio_preview: bool = False) -> list[dict]:
    if not isinstance(raw_segs, list) or not raw_segs:
        reasons.append("segments 缺失或不是数组")
        return []
    out = []
    # Match by character offset, even if a reply has regrouped individual words.
    line_lang = detect_lang(line.text, lang_hint)
    char_langs = [seg.lang for seg in line.segments for _ in seg.surface]
    pos = 0
    for i, rs in enumerate(raw_segs):
        if not isinstance(rs, dict):
            reasons.append(f"segment[{i}] 不是对象")
            continue
        surface = rs.get("surface")
        if not isinstance(surface, str):
            reasons.append(f"segment[{i}].surface 缺失")
            continue
        langs = set(char_langs[pos:pos + len(surface)])
        pos += len(surface)
        if audio_preview and "keep_id" in rs:
            cur = line.segments[i] if i < len(line.segments) else None
            if cur is None or cur.id != rs["keep_id"] or cur.surface != surface:
                reasons.append(f"segment[{i}] 听音预览的词组与原文不一致")
                continue
            out.append({"surface": surface, "reading": cur.reading, "lang": cur.lang,
                        "units": [u.reading for u in cur.units], "katakana": cur.katakana,
                        "hidden": cur.hidden, "keep_id": cur.id})
            continue
        reading = rs.get("reading")
        units = rs.get("units")
        cands = rs.get("candidates") or []
        if rs.get("hidden") is True:
            # 宿敵(ライバル): the brackets hold the reading of the word before them
            inner = surface.strip()
            if (reading is not None and (not isinstance(reading, str) or reading.strip())) or units:
                reasons.append(f"segment[{i}] 设为 hidden 时不能有读音（{surface}）")
                continue
            if (len(inner) < 3 or inner[0] not in "(（" or inner[-1] not in ")）"
                    or not out or not out[-1]["reading"]):
                reasons.append(f"segment[{i}] 只有紧跟在有读音的词后面的括号可以设为 hidden（{surface}）")
                continue
            out.append({"surface": surface, "reading": None, "units": None, "lang": "ja", "candidates": [],
                        "uncertain": False, "wrap_before": rs.get("wrap") is True, "hidden": True, "katakana": False})
            continue
        if reading is not None and not isinstance(reading, str):
            reasons.append(f"segment[{i}].reading 不是字符串")
            continue
        if units is not None and (not isinstance(units, list) or not all(isinstance(u, str) and u for u in units)):
            reasons.append(f"segment[{i}].units 必须是非空字符串数组")
            continue
        if not isinstance(cands, list) or not all(isinstance(c, str) for c in cands):
            reasons.append(f"segment[{i}].candidates 必须是字符串数组")
            continue
        reading = (reading or "").strip()
        han_count = sum(is_kanji(c) for c in surface)
        has_cjk = bool(han_count) or any(is_kana(c) for c in surface)
        is_latin = has_latin(surface) and not has_cjk
        if len(langs) > 1 and langs.intersection({"zh", "yue"}):
            reasons.append(f"segment[{i}] 不可合并不同语言的片段（{surface}）")
            continue
        expected_lang = next(iter(langs), line_lang) if len(langs) <= 1 else line_lang
        lang = expected_lang if expected_lang in ("zh", "yue") and not is_latin else "ja"
        katakana = False
        raw_reading = reading
        raw_units = list(units) if units is not None else None
        if reading:
            if lang in ("zh", "yue"):
                name = "拼音" if lang == "zh" else "粤拼"
                reading = _romanized(reading, lang)
                units = [_romanized(u, lang) for u in units] if units is not None else [reading]
                cands = [_romanized(c, lang) for c in cands if c]
                if rs.get("lang", lang) != lang or not all(re.fullmatch("[a-z]+", u) for u in [reading, *units, *cands]):
                    reasons.append(f"segment[{i}] 读音必须是不带声调的{name}（{surface}）")
                    continue
                if han_count and (len(units) != han_count or han_count != len(surface)):
                    reasons.append(f"segment[{i}] {name}每个汉字需要一个单元（{surface}）")
                    continue
                raw_reading, raw_units = reading, units
            elif is_kana_text(reading):
                katakana = keeps_katakana(surface, reading)  # 宿敵 → ライバル, as the lyrics book writes it
                reading = to_hiragana(reading)
                units = [to_hiragana(u) for u in units] if units else None
                cands = [to_hiragana(c) for c in cands]
                if is_kana_text(surface):
                    err = _kana_reading_ok(surface, reading)
                    if err:
                        reasons.append(f"segment[{i}]: {err}")
                        continue
            elif is_latin and re.fullmatch(r"[a-z' ]+", reading.lower()):
                lang = "en"
                reading = reading.lower()
                raw_reading = reading
            else:
                reasons.append(f"segment[{i}] 读音必须是假名（{surface} -> {reading}）")
                continue
            if units is not None and "".join(units) != reading:
                reasons.append(f"segment[{i}] units {units} 拼接后不等于 reading {reading}")
                continue
            if lang == "ja" and letter_name(surface.strip()):
                units = [reading]  # a spelled-out letter is one unit, however the reply split it
                raw_units = None
        else:
            if has_cjk:
                reasons.append(f"segment[{i}] 缺少读音（{surface}）")
                continue
            units = None
            raw_units = None
            if is_latin:
                lang = "en"
        out.append({"surface": surface, "reading": reading or None, "units": units, "lang": lang,
                    "raw_reading": raw_reading or None, "raw_units": raw_units,
                    "candidates": [c for c in cands if c], "uncertain": bool(rs.get("uncertain", False)),
                    "wrap_before": rs.get("wrap") is True, "katakana": katakana and lang == "ja", "hidden": False})
    if "".join(s["surface"] for s in out) != line.text and not reasons:
        reasons.append("surface 拼接结果与当前原文不一致")
    return out


def _spans(segs: Iterable) -> list[tuple[int, int, Any]]:
    pos, out = 0, []
    for s in segs:
        surf = s["surface"] if isinstance(s, dict) else s.surface
        out.append((pos, pos + len(surf), s))
        pos += len(surf)
    return out


def validate_patch(doc: LyricsDoc, patch_obj: Any, roundtrips: Sequence[AiRoundtrip] = (),
                   *, audio_preview: bool = False) -> PatchReport:
    rep = PatchReport(ok=False, snapshot=None, roundtrip_id=None)
    if not isinstance(patch_obj, dict):
        rep.errors.append("回传内容不是 JSON 对象")
        return rep
    fmt = patch_obj.get("format")
    if fmt is not None and fmt != FMT_READING_PATCH:
        rep.errors.append(f"未知格式 {fmt!r}")
    ver = patch_obj.get("version", PATCH_VERSION)
    if ver != PATCH_VERSION:
        rep.errors.append(f"不支持的补丁版本 {ver!r}")
    time_keys = _find_time_keys(patch_obj)
    if time_keys:
        rep.errors.append("回传包含时间相关字段，AI 不得修改时间: " + ", ".join(time_keys[:10]))
    lines = patch_obj.get("lines")
    if not isinstance(lines, list):
        rep.errors.append("缺少 lines 数组")
    snap = patch_obj.get("snapshot")
    rep.snapshot = snap if isinstance(snap, str) else None
    rt = next((r for r in reversed(roundtrips) if r.snapshot_id == rep.snapshot), None) if rep.snapshot else None
    if rt is None:
        rep.warnings.append("未找到对应的提示词快照，将逐行按当前原文校验")
    else:
        rep.roundtrip_id = rt.id
        if rt.text_revision != doc.text_revision():
            rep.warnings.append("生成提示词后歌词已变更，建议重新生成提示词；逐行按当前原文校验")
        elif rt.reading_revision != doc.reading_revision():
            rep.warnings.append("生成提示词后读音已被修改，相关行将提示重新生成")
    if rep.errors:
        return rep

    current = {ln.id: ln for ln in doc.lines}
    seen: set[str] = set()
    order: list[str] = []
    line_hashes = (rt.report.get("line_hashes", {}) if rt else {}) or {}
    for i, pl in enumerate(lines):
        if not isinstance(pl, dict):
            rep.lines.append(LinePatchResult(line_id=f"#{i}", status="invalid", reasons=["行不是对象"]))
            continue
        lid = pl.get("id")
        lid = str(lid) if lid is not None else f"#{i}"
        text = pl.get("text")
        if lid in seen:
            rep.lines.append(LinePatchResult(line_id=lid, status="duplicate", reasons=["行 ID 重复"]))
            continue
        seen.add(lid)
        order.append(lid)
        ln = current.get(lid)
        if ln is None:
            rep.lines.append(LinePatchResult(line_id=lid, status="unknown_line", reasons=["当前歌词中不存在该行 ID"]))
            continue
        if not isinstance(text, str) or _OMISSION_RE.match(text) or (
                isinstance(pl.get("segments"), list) and any(
                    isinstance(s, dict) and isinstance(s.get("surface"), str) and _OMISSION_RE.match(s["surface"])
                    for s in pl["segments"]) and not _OMISSION_RE.match(ln.text)):
            rep.lines.append(LinePatchResult(line_id=lid, status="invalid",
                                             reasons=["该行被省略（如“同上”）或缺少原文"]))
            continue
        if text != ln.text:
            rep.lines.append(LinePatchResult(line_id=lid, status="stale_text",
                                             reasons=[f"原文不一致：回传 {text!r}，当前 {ln.text!r}"]))
            continue
        current_hash = line_reading_hash(ln, doc.language)
        status_reading_changed = lid in line_hashes and line_hashes[lid] != current_hash
        reasons: list[str] = []
        segs = _validate_segments(ln, pl.get("segments"), reasons, lang_hint=doc.language, audio_preview=audio_preview)
        if reasons:
            rep.lines.append(LinePatchResult(line_id=lid, status="invalid", reasons=reasons))
            continue
        # locked segments: patch must keep the same span; their content is preserved
        locked_conflict = []
        patch_spans = {(a, b): s for a, b, s in _spans(segs)}
        for a, b, cur in _spans(ln.segments):
            if _is_locked(cur) and (a, b) not in patch_spans:
                locked_conflict.append(cur.surface)
        if locked_conflict:
            rep.lines.append(LinePatchResult(line_id=lid, status="locked_skipped", segments=segs,
                                             reasons=["补丁的切分与人工锁定片段冲突: " + "、".join(locked_conflict)]))
            continue
        diff = _diff(ln, segs)
        status = "stale_reading" if status_reading_changed else "ok"
        lr = LinePatchResult(line_id=lid, status=status, segments=segs, diff=diff)
        rep.validated_hashes[lid] = current_hash
        if status_reading_changed:
            lr.reasons.append("生成提示词后该行读音已被修改，请重新生成提示词")
        if any(d.locked and d.changed for d in diff):
            lr.reasons.append("人工锁定片段将保持原读音，不被补丁覆盖")
        rep.lines.append(lr)

    expected = rt.line_ids if rt else []
    rep.missing_line_ids = [lid for lid in expected if lid not in seen]
    if rep.missing_line_ids:
        rep.warnings.append(f"回传缺少 {len(rep.missing_line_ids)} 行（可能被省略），这些行不会更新: "
                            + ", ".join(rep.missing_line_ids[:10]))
    if expected:
        exp_order = [lid for lid in expected if lid in seen]
        got_order = [lid for lid in order if lid in set(expected)]
        if exp_order != got_order:
            rep.warnings.append("回传行顺序与提示词不一致（已按行 ID 匹配）")
    rep.ok = any(lr.applicable for lr in rep.lines)
    return rep


def _diff(line: Line, segs: list[dict]) -> list[SegmentDiff]:
    cur_spans = {(a, b): s for a, b, s in _spans(line.segments)}
    out = []
    locked_before = False  # (as apply_patch: brackets after a confirmed word are not hidden)
    for a, b, s in _spans(segs):
        cur = cur_spans.get((a, b))
        new_units = s["units"] if s["units"] is not None else (
            [m.text for m in split_morae(s["reading"])] if s["reading"] and s["lang"] == "ja"
            else ([s["reading"]] if s["reading"] else []))
        old_units = [u.reading for u in cur.units] if cur else []
        old_reading = cur.reading if cur else None
        locked = bool(cur and _is_locked(cur))
        kata, hidden = bool(s.get("katakana")), bool(s.get("hidden")) and not locked_before
        locked_before = locked or (locked_before and bool(s.get("hidden")))
        changed = (old_reading != s["reading"] or old_units != new_units or cur is None or cur.lang != s["lang"]
                   or (cur.katakana, cur.hidden) != (kata, hidden))
        out.append(SegmentDiff(surface=s["surface"], old_reading=old_reading, new_reading=s["reading"],
                               old_units=old_units, new_units=new_units, changed=changed, locked=locked,
                               katakana=kata, hidden=hidden))
    return out


def apply_patch(doc: LyricsDoc, report: PatchReport, *, include_line_ids: Optional[Sequence[str]] = None,
                include_stale_reading: bool = False,
                reading_source: ReadingSource = "ai") -> tuple[LyricsDoc, dict]:
    """Return a new document with the applicable lines' readings replaced.

    Only segments are touched; times, anchors, offsets and line metadata are
    never modified.  Confirmed / manual segments are kept verbatim.
    """
    new_doc = doc.model_copy(deep=True)
    lines = {ln.id: ln for ln in new_doc.lines}
    allowed = set(include_line_ids) if include_line_ids is not None else None
    applied, unchanged, skipped, conflicts = [], [], [], []
    for lr in report.lines:
        ok = lr.status == "ok" or (include_stale_reading and lr.status == "stale_reading")
        if not ok or (allowed is not None and lr.line_id not in allowed):
            skipped.append(lr.line_id)
            continue
        ln = lines.get(lr.line_id)
        # The audio path has separate window and track preconditions, and
        # preserves live display-only edits. AI can replace whole word spans.
        if ln is None or (reading_source == "ai" and
                          report.validated_hashes.get(lr.line_id) != line_reading_hash(ln, doc.language)):
            skipped.append(lr.line_id)
            conflicts.append(lr.line_id)
            continue
        if "".join(s["surface"] for s in lr.segments) != ln.text:
            skipped.append(lr.line_id)
            continue
        cur_spans = {(a, b): s for a, b, s in _spans(ln.segments)}
        new_segs: list[Segment] = []
        locked_before = False  # the word before kept its confirmed reading
        for a, b, spec in _spans(lr.segments):
            cur = cur_spans.get((a, b))
            if reading_source == "asr" and "keep_id" in spec:
                if cur is None or cur.id != spec["keep_id"]:
                    raise ValueError("听音预览的词组已变化")
                new_segs.append(cur)
                continue
            if cur is not None and _is_locked(cur):
                # the reading stays as confirmed; the line-break hint is display only and still taken
                new_segs.append(cur.model_copy(update={"wrap_before": bool(spec.get("wrap_before"))}))
                locked_before = True
                continue
            seg = _segment_from_spec(spec, reading_source=reading_source)
            if seg.hidden and locked_before:
                seg.hidden = False  # its word keeps another reading: the brackets stay shown
            locked_before = locked_before and seg.hidden
            if cur is not None:
                seg.id = cur.id
                if reading_source == "asr":
                    seg.show_ruby, seg.ruby_script, seg.ruby_text = cur.show_ruby, cur.ruby_script, cur.ruby_text
                    seg.wrap_before, seg.align_mode, seg.note = cur.wrap_before, cur.align_mode, cur.note
                if [u.reading for u in cur.units] == [u.reading for u in seg.units]:
                    for nu, ou in zip(seg.units, cur.units):
                        nu.id = ou.id
            new_segs.append(seg)
        before = [s.model_dump() for s in ln.segments]
        ln.segments = new_segs
        (applied if [s.model_dump() for s in new_segs] != before else unchanged).append(lr.line_id)
    summary = {"applied": applied, "unchanged": unchanged, "skipped": skipped}
    if conflicts:
        summary["conflicts"] = conflicts
    return new_doc, summary


def _segment_from_spec(spec: dict, *, reading_source: ReadingSource = "ai") -> Segment:
    reading = spec["reading"]
    lang = spec["lang"]
    if reading:
        preserve = lang == "ja" and not is_kana_text(spec["surface"].strip())
        raw_r = spec.get("raw_reading") or reading
        raw_u = spec.get("raw_units") if spec.get("raw_units") is not None else spec["units"]
        units = units_from_spec(raw_r if preserve else reading, raw_u if preserve else spec["units"], lang,
                                preserve_ruby=preserve)
        seg = Segment(surface=spec["surface"], reading=reading, lang=lang, units=units, reading_source=reading_source,
                      confirmed=False, uncertain=spec["uncertain"], candidates=list(spec["candidates"]),
                      wrap_before=bool(spec.get("wrap_before")), katakana=bool(spec.get("katakana")))
        _assign_surfaces(seg)
        if lang in ("zh", "yue") and len(seg.surface) == len(seg.units):
            for u, ch in zip(seg.units, seg.surface):
                u.surface = ch
        if lang == "en":
            for u in seg.units:
                u.surface = spec["surface"] if len(seg.units) == 1 else ""
    else:
        seg = Segment(surface=spec["surface"], reading=None, lang=lang, units=[], reading_source="none",
                      wrap_before=bool(spec.get("wrap_before")), hidden=bool(spec.get("hidden")))
    return seg
