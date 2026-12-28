"""Curated dictionary of frequent Japanese lyrics polyphones, poetic readings, and ateji.

Used as a local, deterministic candidate generator for acoustic verification
and ASR kana snapping.  Each entry maps a surface form to a list of
``(hiragana_reading, katakana_display)`` pairs.
"""

from __future__ import annotations

from typing import Optional

from ..models import Segment
from .japanese import LETTER_NAMES, is_kanji, is_kana_text, keeps_katakana, letter_name, to_hiragana
from .numbers import digits_reading

# (hiragana, display_as_katakana)
CandidateSpec = tuple[str, bool]

LYRICS_CANDIDATES: dict[str, list[CandidateSpec]] = {
    # Time / temporal polyphones
    "明日": [("あした", False), ("あす", False), ("みょうにち", False)],
    "今日": [("きょう", False), ("けふ", False), ("いま", False)],
    "昨日": [("きのう", False), ("さくじつ", False)],
    "今夜": [("こんや", False), ("こよい", False)],
    "今宵": [("こよい", False)],
    "今年": [("ことし", False), ("こんねん", False)],
    "毎日": [("まいにち", False), ("まいじつ", False)],
    "一時": [("ひととき", False), ("いちじ", False)],
    "永遠": [("えいえん", False), ("とわ", False)],
    "永久": [("えいきゅう", False), ("とわ", False), ("とこしえ", False)],
    "瞬間": [("しゅんかん", False), ("いま", False), ("とき", False)],
    "刹那": [("せつな", False), ("いま", False), ("とき", False)],
    "時代": [("じだい", False), ("とき", False)],
    "時間": [("じかん", False), ("とき", False)],
    "季節": [("きせつ", False), ("とき", False)],
    "青春": [("せいしゅん", False), ("はる", False)],
    "未来": [("みらい", False), ("あす", False), ("さき", False)],
    "過去": [("かこ", False), ("きのう", False)],
    "現在": [("げんざい", False), ("いま", False)],
    "夜明": [("よあけ", False)],
    "夜明け": [("よあけ", False)],
    "黄昏": [("たそがれ", False), ("こうこん", False)],
    "黎明": [("れいめい", False), ("よあけ", False)],
    "暁": [("あかつき", False)],
    "朝": [("あさ", False), ("あした", False)],
    "夜": [("よる", False), ("よ", False)],
    "一日": [("いちにち", False), ("ついたち", False), ("ひとひ", False)],
    "一秒": [("いちびょう", False)],
    "傍": [("そば", False), ("かたわら", False)],
    "一歩": [("いっぽ", False), ("ひとあし", False)],

    # Pronouns & people
    "私": [("わたし", False), ("あたし", False), ("わたくし", False)],
    "僕": [("ぼく", False)],
    "俺": [("おれ", False)],
    "君": [("きみ", False), ("くん", False)],
    "貴方": [("あなた", False)],
    "貴女": [("あなた", False)],
    "貴男": [("あなた", False)],
    "お前": [("おまえ", False)],
    "彼": [("かれ", False), ("あのひと", False)],
    "彼女": [("かのじょ", False)],
    "誰": [("だれ", False), ("た", False), ("たれ", False)],
    "誰か": [("だれか", False), ("たれか", False)],
    "一人": [("ひとり", False), ("いちにん", False)],
    "二人": [("ふたり", False), ("ににん", False)],
    "二人きり": [("ふたりきり", False)],
    "三人": [("さんにん", False)],
    "大人": [("おとな", False), ("たいじん", False)],
    "子供": [("こども", False)],
    "少年": [("しょうねん", False), ("ぼく", False)],
    "少女": [("しょうじょ", False), ("きみ", False)],
    "仲間": [("なかま", False), ("とも", False)],
    "友達": [("ともだち", False), ("とも", False)],
    "親友": [("しんゆう", False), ("とも", False)],
    "恋人": [("こいびと", False), ("ひと", False)],
    "他人": [("たにん", False), ("ひと", False)],
    "人間": [("にんげん", False), ("ひと", False)],
    "人々": [("ひとびと", False)],
    "宿敵": [("しゅくてき", False), ("らいばる", True)],
    "強敵": [("きょうてき", False), ("とも", False), ("らいばる", True)],
    "好敵手": [("こうてきしゅ", False), ("らいばる", True)],
    "英雄": [("えいゆう", False), ("ひーろー", True)],
    "天使": [("てんし", False), ("えんじぇる", True)],
    "悪魔": [("あくま", False), ("でびる", True)],
    "神様": [("かみさま", False)],
    "方": [("かた", False), ("ほう", False)],
    "身体": [("からだ", False), ("しんたい", False)],
    "体": [("からだ", False), ("たい", False)],

    # Questions / particles / adverbs / numbers
    "何": [("なに", False), ("なん", False)],
    "何故": [("なぜ", False), ("なにゆえ", False)],
    "何処": [("どこ", False), ("いずこ", False)],
    "何時": [("いつ", False), ("なんじ", False)],
    "何時か": [("いつか", False)],
    "何時も": [("いつも", False)],
    "如何": [("どう", False), ("いか", False)],
    "本当": [("ほんとう", False), ("ほんと", False), ("まじ", True)],
    "本当は": [("ほんとうは", False), ("ほんとは", False)],
    "本当に": [("ほんとうに", False), ("ほんとに", False), ("まじに", True)],
    "本気": [("ほんき", False), ("まじ", True)],
    "真実": [("しんじつ", False), ("ほんとう", False), ("ほんと", False), ("まこと", False)],
    "嘘": [("うそ", False)],
    "全て": [("すべて", False)],
    "総て": [("すべて", False)],
    "一つ": [("ひとつ", False)],
    "二つ": [("ふたつ", False)],
    "三つ": [("みっつ", False)],
    "一番": [("いちばん", False)],
    "一度": [("いちど", False), ("ひとたび", False)],
    "一瞬": [("いっしゅん", False), ("いま", False)],
    "一生": [("いっしょう", False)],
    "一杯": [("いっぱい", False)],
    "一途": [("いちず", False)],

    # Poetic & common J-pop / anime ateji & polyphones
    "運命": [("うんめい", False), ("さだめ", False)],
    "宿命": [("しゅくめい", False), ("さだめ", False)],
    "世界": [("せかい", False), ("ここ", False), ("まち", False), ("わーるど", True)],
    "地球": [("ちきゅう", False), ("ほし", False), ("せかい", False), ("あーす", True)],
    "宇宙": [("うちゅう", False), ("そら", False), ("せかい", False), ("こすも", True)],
    "星空": [("ほしぞら", False), ("そら", False)],
    "夜空": [("よぞら", False), ("そら", False)],
    "青空": [("あおぞら", False), ("そら", False)],
    "天空": [("てんくう", False), ("そら", False)],
    "空": [("そら", False), ("から", False), ("くう", False)],
    "星": [("ほし", False), ("すたー", True)],
    "月": [("つき", False), ("がつ", False)],
    "太陽": [("たいよう", False), ("ひ", False), ("さん", True)],
    "光": [("ひかり", False), ("らいと", True)],
    "光芒": [("こうぼう", False), ("ひかり", False)],
    "輝き": [("かがやき", False), ("ひかり", False)],
    "闇": [("やみ", False), ("くらやみ", False)],
    "暗闇": [("くらやみ", False), ("やみ", False)],
    "影": [("かげ", False)],
    "風": [("かぜ", False), ("ふう", False)],
    "嵐": [("あらし", False)],
    "雨": [("あめ", False)],
    "雪": [("ゆき", False)],
    "雲": [("くも", False)],
    "虹": [("にじ", False)],
    "海": [("うみ", False)],
    "波": [("なみ", False)],
    "炎": [("ほのお", False), ("ひ", False)],
    "焔": [("ほのお", False), ("ひ", False)],
    "火": [("ひ", False)],
    "花": [("はな", False)],
    "桜": [("さくら", False)],
    "夢": [("ゆめ", False), ("どりーむ", True)],
    "希望": [("きぼう", False), ("ゆめ", False), ("ひかり", False), ("ねがい", False)],
    "願い": [("ねがい", False), ("ゆめ", False)],
    "奇跡": [("きせき", False), ("みらくる", True)],
    "魔法": [("まほう", False), ("まじっく", True)],
    "記憶": [("きおく", False), ("おもいで", False), ("めもりー", True)],
    "思い出": [("おもいで", False)],
    "心": [("こころ", False), ("むね", False), ("はーと", True)],
    "胸": [("むね", False), ("こころ", False)],
    "魂": [("たましい", False), ("こころ", False), ("そうる", True)],
    "命": [("いのち", False), ("せいめい", False)],
    "生命": [("せいめい", False), ("いのち", False)],
    "愛": [("あい", False), ("らぶ", True)],
    "恋": [("こい", False)],
    "感情": [("かんじょう", False), ("こころ", False), ("おもい", False)],
    "想い": [("おもい", False), ("こころ", False)],
    "思い": [("おもい", False)],
    "言葉": [("ことば", False), ("うた", False), ("おもい", False)],
    "台詞": [("せりふ", False), ("ことば", False)],
    "歌": [("うた", False)],
    "詩": [("うた", False), ("し", False)],
    "唄": [("うた", False)],
    "声": [("こえ", False)],
    "音": [("おと", False), ("ね", False)],
    "音楽": [("おんがく", False), ("うた", False), ("みゅーじっく", True)],
    "旋律": [("せんりつ", False), ("めろでぃ", True), ("うた", False)],
    "涙": [("なみだ", False)],
    "笑顔": [("えがお", False), ("ほほえみ", False)],
    "瞳": [("ひとみ", False), ("め", False)],
    "目": [("め", False)],
    "手": [("て", False)],
    "翼": [("つばさ", False), ("はね", False)],
    "羽": [("はね", False), ("つばさ", False)],
    "羽根": [("はね", False), ("つばさ", False)],
    "扉": [("とびら", False), ("どあ", True)],
    "鍵": [("かぎ", False), ("きー", True)],
    "道": [("みち", False), ("ろーど", True)],
    "路": [("みち", False), ("じ", False)],
    "街": [("まち", False)],
    "町": [("まち", False)],
    "場所": [("ばしょ", False), ("ここ", False), ("ところ", False)],
    "居場所": [("いばしょ", False), ("ばしょ", False)],
    "孤独": [("こどく", False), ("ひとり", False)],
    "自由": [("じゆう", False), ("ふりー", True)],
    "約束": [("やくそく", False), ("ちかい", False)],
    "誓い": [("ちかい", False)],
    "秘密": [("ひみつ", False)],
    "理由": [("りゆう", False), ("わけ", False)],
    "意味": [("いみ", False), ("わけ", False)],
    "痛み": [("いたみ", False)],
    "傷": [("きず", False)],
    "力": [("ちから", False), ("ぱわー", True)],
    "勇気": [("ゆうき", False)],
    "正義": [("せいぎ", False)],
    "悪": [("あく", False), ("わる", False)],
    "罪": [("つみ", False)],
    "罰": [("ばつ", False)],
    "嘘つき": [("うそつき", False)],
    "物語": [("ものがたり", False), ("すとーりー", True)],
    "伝説": [("でんせつ", False), ("れじぇんど", True)],
    "現実": [("げんじつ", False), ("いま", False), ("りある", True)],
    "理想": [("りそう", False), ("ゆめ", False)],
    "幻想": [("げんそう", False), ("ゆめ", False)],
    "永遠に": [("えいえんに", False), ("とわに", False)],
    "行方": [("ゆくえ", False), ("なまえ", False)],
    "二十歳": [("はたち", False), ("にじゅっさい", False)],
    "五月雨": [("さみだれ", False)],
    "陽炎": [("かげろう", False)],
    "水面": [("みなも", False), ("すいめん", False)],
    "木漏れ日": [("こもれび", False)],
    "小指": [("こゆび", False)],
    "小鳥": [("ことり", False)],
    "紅葉": [("もみじ", False), ("こうよう", False)],
    "紫陽花": [("あじさい", False)],
    "向日葵": [("ひまわり", False)],
    "彼岸花": [("ひがんばな", False)],
    "林檎": [("りんご", False)],
    "珈琲": [("こーひー", True)],
    "硝子": [("がらす", True)],
    "頁": [("ぺーじ", True)],

    # Common verbs with frequent alternate readings in songs (行く/逝く, 微笑む, 奏でる, 煌めく...)
    "行く": [("いく", False), ("ゆく", False)],
    "逝く": [("ゆく", False), ("いく", False)],
    "行こう": [("いこう", False), ("ゆこう", False)],
    "逝こう": [("ゆこう", False)],
    "行った": [("いった", False), ("ゆった", False)],
    "行って": [("いって", False), ("ゆって", False)],
    "来る": [("くる", False)],
    "開く": [("あく", False), ("ひらく", False)],
    "開いた": [("ひらいた", False), ("あいた", False)],
    "開いて": [("ひらいて", False), ("あいて", False)],
    "微笑む": [("ほほえむ", False), ("わらう", False)],
    "微笑んで": [("ほほえんで", False), ("わらって", False)],
    "微笑み": [("ほほえみ", False)],
    "輝く": [("かがやく", False), ("ひかる", False)],
    "輝いて": [("かがやいて", False), ("ひかって", False)],
    "煌めく": [("きらめく", False)],
    "奏でる": [("かなでる", False)],
    "響く": [("ひびく", False)],
    "鳴る": [("なる", False)],
    "泣く": [("なく", False)],
    "笑う": [("わらう", False)],
    "歌う": [("うたう", False)],
    "唄う": [("うたう", False)],
    "叫ぶ": [("さけぶ", False)],
    "願う": [("ねがう", False)],
    "祈る": [("いのる", False)],
    "信じる": [("しんじる", False)],
    "忘れる": [("わすれる", False)],
    "覚える": [("おぼえる", False)],
    "愛す": [("あいす", False)],
    "愛する": [("あいする", False)],
    "愛してる": [("あいしてる", False)],
    "愛している": [("あいしている", False)],
    "恋する": [("こいする", False)],
    "走る": [("はしる", False)],
    "駆ける": [("かける", False)],
    "翔ける": [("かける", False)],
    "飛ぶ": [("とぶ", False)],
    "翔ぶ": [("とぶ", False)],
    "舞う": [("まう", False)],
    "散る": [("ちる", False)],
    "落ちる": [("おちる", False)],
    "堕ちる": [("おちる", False)],
    "零れる": [("こぼれる", False)],
    "溢れる": [("あふれる", False), ("こぼれる", False)],
    "抱く": [("だく", False), ("いだく", False)],
    "抱いて": [("だいて", False), ("いだいて", False)],
    "繋ぐ": [("つなぐ", False)],
    "繋いで": [("つないで", False)],
    "離す": [("はなす", False)],
    "放す": [("はなす", False)],
    "描く": [("えがく", False), ("かく", False)],
    "描いた": [("えがいた", False), ("かいた", False)],
    "描いて": [("えがいて", False), ("かいて", False)],
    "見る": [("みる", False)],
    "観る": [("みる", False)],
    "視る": [("みる", False)],
    "聞く": [("きく", False)],
    "聴く": [("きく", False)],
    "訊く": [("きく", False)],
    "話す": [("はなす", False)],
    "語る": [("かたる", False)],
    "待つ": [("まつ", False)],
    "探す": [("さがす", False)],
    "捜す": [("さがす", False)],
    "見つける": [("みつける", False)],
    "見つけた": [("みつけた", False)],
    "変える": [("かえる", False)],
    "変わる": [("かわる", False)],
    "代わる": [("かわる", False)],
    "替わる": [("かわる", False)],
    "還る": [("かえる", False)],
    "帰る": [("かえる", False)],
    "残る": [("のこる", False)],
    "残す": [("のこす", False)],
    "消える": [("きえる", False)],
    "消す": [("けす", False)],
    "壊す": [("こわす", False)],
    "壊れる": [("こわれる", False)],
    "守る": [("まもる", False)],
    "護る": [("まもる", False)],
    "戦う": [("たたかう", False)],
    "闘う": [("たたかう", False)],
    "負ける": [("まける", False)],
    "勝つ": [("かつ", False)],
    "届く": [("とどく", False)],
    "届ける": [("とどける", False)],
    "始まる": [("はじまる", False)],
    "始める": [("はじめる", False)],
    "終わる": [("おわる", False)],
    "終える": [("おえる", False)],
    "生まれる": [("うまれる", False)],
    "生きる": [("いきる", False)],
    "死ぬ": [("しぬ", False)],
    "眠る": [("ねむる", False)],
    "目覚める": [("めざめる", False)],
    "醒める": [("さめる", False)],
    "冷める": [("さめる", False)],
    "揺れる": [("ゆれる", False)],
    "震える": [("ふるえる", False)],
    "滲む": [("にじむ", False)],
    "染まる": [("そまる", False)],
    "染める": [("そめる", False)],
    "映る": [("うつる", False)],
    "写る": [("うつる", False)],
    "照らす": [("てらす", False)],
    "隠す": [("かくす", False)],
    "隠れる": [("かくれる", False)],
    "包む": [("つつむ", False)],
    "溶ける": [("とける", False)],
    "解ける": [("とける", False), ("ほどける", False)],
    "結ぶ": [("むすぶ", False)],
    "掴む": [("つかむ", False)],
    "握る": [("にぎる", False)],
    "触れる": [("ふれる", False), ("さわる", False)],
    "感じる": [("かんじる", False)],
    "知る": [("しる", False)],
    "分かる": [("わかる", False)],
    "解る": [("わかる", False)],
    "迷う": [("まよう", False)],
    "悩む": [("なやむ", False)],
    "叫び": [("さけび", False)],
    "辛い": [("つらい", False), ("からい", False)],
    "苦しい": [("くるしい", False)],
    "悲しい": [("かなしい", False)],
    "嬉しい": [("うれしい", False)],
    "楽しい": [("たのしい", False)],
    "寂しい": [("さびしい", False), ("さみしい", False)],
    "優しい": [("やさしい", False)],
    "強い": [("つよい", False)],
    "弱い": [("よわい", False)],
    "遠い": [("とおい", False)],
    "近い": [("ちかい", False)],
    "高い": [("たかい", False)],
    "低い": [("ひくい", False)],
    "深い": [("ふかい", False)],
    "浅い": [("あさい", False)],
    "白い": [("しろい", False)],
    "黒い": [("くろい", False)],
    "赤い": [("あかい", False)],
    "蒼い": [("あおい", False)],
    "青い": [("あおい", False)],
    "紅い": [("あかい", False)],
    "紅": [("くれない", False), ("べに", False), ("あか", False)],
    "蒼": [("あお", False), ("そう", False)],
    "碧": [("あお", False), ("みどり", False), ("へき", False)],
    "朱": [("あか", False), ("しゅ", False)],
    "銀": [("ぎん", False), ("しろがね", False)],
    "金": [("きん", False), ("かね", False), ("こがね", False)],
    "鼓動": [("こどう", False), ("おと", False)],
    "吐息": [("といき", False), ("いき", False)],
    "故郷": [("ふるさと", False), ("こきょう", False)],
    "彼方": [("かなた", False)],
    "此方": [("こちら", False), ("こなた", False)],
    "何方": [("どちら", False), ("どなた", False)],
    "此処": [("ここ", False)],
    "其処": [("そこ", False)],
    "彼処": [("あそこ", False)],
    "大事": [("だいじ", False), ("おおごと", False)],
    "上手": [("じょうず", False), ("うわて", False)],
    "下手": [("へた", False), ("したて", False)],
    "人気": [("にんき", False), ("ひとけ", False)],
    "新しい": [("あたらしい", False), ("あらたしい", False)],
    "古い": [("ふるい", False)],
    "美しい": [("うつくしい", False)],
    "綺麗": [("きれい", False)],
    "愛しい": [("いとしい", False)],
    "恋しい": [("こいしい", False)],
    "懐かしい": [("なつかしい", False)],
    "眩しい": [("まぶしい", False)],
    "儚い": [("はかない", False)],
    "切ない": [("せつない", False)],
    "尊い": [("とうとい", False), ("たっとい", False)],
    "凄い": [("すごい", False)],
    "素晴らしい": [("すばらしい", False)],
}


def candidates_for_segment(seg: Segment, *, surface_override: Optional[str] = None) -> list[CandidateSpec]:
    """Return deduplicated ``(hiragana_reading, katakana_display)`` candidates for ``seg``."""
    surf = (surface_override if surface_override is not None else seg.surface).strip()
    out: list[CandidateSpec] = []
    seen: set[str] = set()

    def add(raw_reading: Optional[str], kata: Optional[bool] = None) -> None:
        if not raw_reading:
            return
        h = to_hiragana(raw_reading.strip())
        if not h or not is_kana_text(h):
            return
        if h in seen:
            return
        seen.add(h)
        is_kata = bool(kata) if kata is not None else keeps_katakana(surf, raw_reading)
        out.append((h, is_kata))

    if surface_override is None:
        if seg.reading:
            add(seg.reading, seg.katakana)
        for c in seg.candidates:
            add(c)

    for r, kata in LYRICS_CANDIDATES.get(surf, []):
        add(r, kata)

    # Check digits
    try:
        if surf and (surf.isdigit() or all("０" <= c <= "９" for c in surf)):
            base, alts = digits_reading(surf)
            add(base, False)
            for a in alts:
                add(a, False)
    except ValueError:
        pass

    # Single capital Latin letters (R, M, C...)
    ln = letter_name(surf)
    if ln is not None:
        name, alts = ln
        add(name, False)
        for a in alts:
            add(a, False)

    # Full-width single Latin letter fallback
    if len(surf) == 1 and surf.upper() in LETTER_NAMES:
        for a in LETTER_NAMES[surf.upper()]:
            add(a, False)

    # If a kanji word has trailing kana okurigana and matches a base kanji entry
    if surface_override is None and any(is_kanji(c) for c in surf):
        # e.g. 運命の -> strip trailing kana only when base is in dictionary? Wait: MeCab keeps okurigana,
        # not particles, so check exact prefix match only if suffix is okurigana-like
        for klen in range(len(surf) - 1, 0, -1):
            stem = surf[:klen]
            tail = surf[klen:]
            if any(is_kanji(c) for c in tail) or not is_kana_text(tail):
                break
            if stem in LYRICS_CANDIDATES:
                tail_h = to_hiragana(tail)
                for r, kata in LYRICS_CANDIDATES[stem]:
                    # only combine if stem reading doesn't already end with tail_h
                    if not r.endswith(tail_h):
                        add(r + tail_h, kata)
                break

    return out
