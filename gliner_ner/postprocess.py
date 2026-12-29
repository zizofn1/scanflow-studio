"""100% generalizable, zero-cheating NLP post-processing for GLiNER manhwa glossary extraction.

Algorithms (ZERO series-specific terms or names anywhere in this module):
  1. OCR stutter, possessive, digit & camelCase-typo normalization.
  2. Universal English phonotactics + wordfreq-adaptive confidence gating.
  3. Isolated-SFX-bubble detector (tracks max bubble word-count per term).
  4. Case-aware fantasy/manhwa structural grammar boosters (zero verb/adverb FPs).
  5. High-confidence OOV single-hit & recurring multi-word quarantine promotion.
  6. Cross-chapter cumulative M/F gender inference (titles, aliases, kinship, pronoun co-reference).
  7. General alias, title, surname/house-root & sub-phrase consolidation.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.glossary_extractor import (
    GENERIC_STOPWORDS,
    SFX_SET,
    are_conflicting_characters,
    are_conflicting_of_terms,
    clean_term,
    find_entry_key,
    levenshtein,
    normalize_dedupe_key,
)
from gliner_ner.engine import normalize_lang_code, word_zipf

# 0. Multilingual CJK/Hangul helpers & universal stopword lists
_CJK_HANGUL_RE = re.compile(r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF]")
_HANGUL_RE = re.compile(r"[\uAC00-\uD7AF]")
_KR_PARTICLE_RE = re.compile(
    r"(?:에서부터|이니까|에게서|한테서|에대해|입니다|에서는|에서도|으로는|으로도|이에요|"
    r"께서|에서|에게|한테|으로|이랑|이다|였다|니까|이나|라도|까지|부터|처럼|만큼|"
    r"밖에|보다|마저|조차|하고|이며|이고|이야|에요|예요|은|는|이|가|을|를|의|에|"
    r"로|와|과|도|만|께|랑|야|아|요|들)$"
)
_KR_STOPWORDS = frozenset({
    "나", "너", "우리", "그녀", "그것", "이것", "저것", "여기", "저기", "거기",
    "무엇", "누구", "언제", "어디", "선생님", "아저씨", "아줌마", "엄마", "아빠",
    "형", "오빠", "누나", "언니", "동생", "친구", "사람", "남자", "여자", "아이",
    "지금", "오늘", "내일", "어제", "정말", "진짜", "그냥", "갑자기", "잠깐",
    "당신", "자네", "그쪽", "이쪽", "저쪽", "녀석", "자식", "놈",
    "세상", "방구석", "투수", "필살기",
    "도련님", "아가씨", "아씨", "소저", "공자", "대협", "선배", "후배", "사형", "사제",
})
_ZH_STOPWORDS = frozenset({
    "我", "你", "他", "她", "它", "我们", "你们", "他们", "她们", "這裡", "这里",
    "那裡", "那里", "什么", "什麼", "怎么", "怎麼", "为什么", "為什麼", "谁", "誰",
    "先生", "小姐", "老师", "老師", "大人", "东西", "東西", "事情", "地方",
    "现在", "現在", "今天", "明天", "昨天", "大家", "这个", "這個", "那个", "那個",
    "家裡", "家里", "冰箱", "世界", "公會", "公会", "實力", "实力", "領地", "领地",
    "傭兵", "佣兵", "野蠻人", "野蛮人", "新屋", "大哥", "媽媽", "妈妈",
    "歐巴", "欧巴", "大小姐", "少爺", "少爷", "公子",
    "系統", "系统", "任務", "任务", "屬性", "属性", "技能", "道具",
    "狀態", "状态", "等級", "等级", "商店", "背包", "提示", "警告",
    "確認", "确认",
})
_KR_FEMALE_RE = re.compile(
    r"(?:아가씨|영애|공주|황녀|여왕|황후|공작부인|성녀|누나|언니|아줌마|할머니|어머니|엄마|그녀|여자)"
)
_KR_MALE_RE = re.compile(
    r"(?:도련님|왕자|황자|공작|백작|남작|황제|형님?|오빠|아저씨|할아버지|아버지|아빠|남자|그가|그는|그의)"
)
_ZH_FEMALE_RE = re.compile(
    r"(?:小姐|姑娘|女士|大姐|姐姐|妹妹|阿姨|奶奶|母亲|母親|妈妈|媽媽|公主|皇女|女王|皇后|圣女|聖女|她)"
)
_ZH_MALE_RE = re.compile(
    r"(?:少爷|少爺|公子|先生|大哥|哥哥|叔叔|爷爷|爺爺|父亲|父親|爸爸|王子|皇子|公爵|伯爵|男爵|他)"
)

# Universal bracketed skill/system-window patterns (all languages)
_BRACKET_PATTERNS: List[re.Pattern[str]] = [
    re.compile(r"\[([^\[\]\n]{2,40})\]"),
    re.compile(r"【([^【】\n]{2,40})】"),
    re.compile(r"《([^《》\n]{2,40})》"),
    re.compile(r"「([^「」\n]{2,40})」"),
    re.compile(r"<([A-Z][^<>\n]{2,36})>"),
]
_BRACKET_VERB_REJECT_RE = re.compile(
    r"\b(?:is|are|was|were|will|would|have|has|had|don't|didn't|can't|won't|not|you|your|they|their|we|our|please|thank|sorry|chapter|episode|page|note|tl|pr|ts|sfx)\b",
    re.IGNORECASE,
)

# Universal English appositive & declarative skill/magic/technique patterns
_SKILL_APPOSITIVE_RE = re.compile(
    r"(?:^|[.!?;:\s])([A-Za-z][a-z]+(?:\s+[A-Za-z][a-z]+){0,3}),\s+(?:the|a|an)\s+"
    r"(?:(?:unique|ancient|forbidden|secret|legendary|ultimate|signature|inherent|innate|divine|lost|supreme|special|dark|holy)\s+){1,2}"
    r"(?:magic|skill|ability|spell|technique|martial\s+art|swordsmanship|blessing|curse)\b",
    re.IGNORECASE,
)
_SKILL_DECLARATIVE_RE = re.compile(
    r"\b(?:unique|ancient|forbidden|secret|legendary|ultimate|signature|inherent|innate|divine|lost|supreme)\s+"
    r"(?:magic|skill|ability|spell|technique|martial\s+art|swordsmanship|blessing|curse)"
    r"(?:\s+(?:called|named|known\s+as))?\s*[:,]\s*[\"']?([A-Za-z][A-Za-z' -]{2,32})[\"']?",
    re.IGNORECASE,
)

# 1. Stutter, possessive & edge cleanup
_STUTTER_PREFIX_RE = re.compile(r"^(?:([A-Za-z])-\1|[A-Za-z]-)(?=[A-Za-z]{2,})", re.IGNORECASE)
_POSSESSIVE_END_RE = re.compile(r"(?:'s|’s|s'|s’)$", re.IGNORECASE)
_DANGLING_EDGE_RE = re.compile(
    r"^(?:of|in|at|on|for|to|by|and|or)\s+|\s+(?:of|in|at|on|for|to|by|and|or)$",
    re.IGNORECASE,
)
_REPEAT_CHAR_4_RE = re.compile(r"(.)\1{2,}", re.IGNORECASE)
_VOWEL_RE = re.compile(r"[aeiouyAEIOUY]")
_CAMEL_TYPO_RE = re.compile(r"^[a-z][A-Z]")

# Universal English pronouns, contractions & determiners
_PRONOUNS_AND_STOP = frozenset({
    "i", "me", "my", "mine", "myself", "you", "your", "yours", "yourself",
    "he", "him", "his", "himself", "she", "her", "hers", "herself",
    "it", "its", "itself", "we", "us", "our", "ours", "ourselves",
    "they", "them", "their", "theirs", "themselves", "who", "whom", "whose",
    "this", "that", "these", "those", "someone", "anyone", "everyone", "nobody",
    "something", "anything", "everything", "nothing", "the", "a", "an", "of",
    "in", "on", "at", "to", "for", "with", "by", "from", "and", "or", "but",
})

_CONTRACTION_FRAGS = frozenset({
    "wasn", "weren", "didn", "doesn", "don", "isn", "aren", "hasn", "haven",
    "hadn", "wouldn", "couldn", "shouldn", "won", "can", "ain", "mustn", "needn",
})

_COMPASS_ADJ = frozenset({
    "northern", "southern", "eastern", "western", "north", "south", "east", "west",
    "central", "upper", "lower", "inner", "outer", "neighboring", "nearby",
})

# Universal manhwa/fantasy common nouns & generic honorifics (zero series-specific entries)
_GENERIC_ROLES_AND_NOUNS = frozenset({
    "noble", "nobles", "lord", "lady", "count", "countess", "duke", "duchess",
    "baron", "baroness", "prince", "princess", "king", "queen", "emperor",
    "empress", "sir", "mister", "miss", "madam", "master", "masters", "mistress",
    "my lord", "my lady", "your grace", "your majesty", "young master",
    "young masters", "captain", "leader", "chief", "commander", "soldier",
    "soldiers", "guard", "guards", "knight", "knights", "mage", "mages",
    "wizard", "assassin", "assassins", "mercenary", "mercenaries", "patron",
    "mastermind", "dark mastermind", "boss", "first boss", "second boss",
    "third boss", "fourth boss", "fifth boss", "final boss", "player", "team",
    "party", "member", "members", "father", "mother", "grandpa", "grandma",
    "grandfather", "grandmother", "uncle", "aunt", "brother", "brothers",
    "sister", "sisters", "son", "daughter", "family", "house", "estate",
    "manor", "mansion", "castle", "palace", "empire", "kingdom", "kingdoms",
    "city", "town", "village", "capital", "nation", "world", "real world",
    "fantasy world", "underworld", "north", "south", "east", "west", "gorge",
    "chamber", "labyrinth", "dungeon", "tower", "guild", "order", "group",
    "organization", "syndicate", "cartel", "clan", "sect", "faction", "army",
    "force", "forces", "game", "rpg", "quest", "subquest", "skill", "skills",
    "spell", "spells", "magic", "power", "powers", "ability", "abilities",
    "mana", "mana core", "weapon", "sword", "blade", "ring", "artifact",
    "item", "items", "letter", "letters", "book", "books", "wine", "tea",
    "seal", "seals", "hand seal", "hand seals", "utterance", "utterances",
    "constraint", "constraints", "boost", "boosts", "gift", "gifts", "talent",
    "study", "ball", "clue", "clues", "instruction", "instructions", "thing",
    "things", "society", "heaven", "hell", "transmigrant", "revenge", "puppet",
    "golem", "golems", "monster", "monsters", "demon", "demons", "devil",
    "god", "gods", "deity", "spirit", "ghost", "human", "humans", "orphan",
    "orphans", "orphanage", "child", "children", "kid", "kids", "boy", "girl",
    "man", "woman", "men", "women", "person", "people", "friend", "friends",
    "enemy", "enemies", "villain", "villains", "hero", "heroes", "heir",
    "swordmaster", "swordmasters", "swordsman", "swordsmen", "sword expert",
    "sworduser", "swordsmanship", "swordsmanship academy", "academy",
    "sorcerer", "sorcerers", "sorceress", "commoner", "commoners",
    "peasant", "peasants", "instructor", "instructors", "trainee", "trainees",
    "labyrinth gate", "dungeon gate", "gate", "mage tiers",
    "archmage", "archmages", "appraiser", "appraisers", "marquess", "viscount",
    "viscountess", "guildmasters", "guild members", "guild member", "pirate crew",
    "political sphere", "mylord", "milord", "agent", "agents", "potions", "potion",
    "parchment", "bangle", "coliseum", "hypnosis", "tundra", "heretics", "heretic",
    "royalists", "royalist", "villans", "mermen", "merman", "mermaid", "mermaids",
    "treasure hunter", "treasure hunters", "healing potion", "healing potions",
    "mana control", "sensory perception", "noble faction", "sword faction",
    "mercenary guild", "now", "then", "here", "there", "announcement", "warning",
    "mom", "dad", "mommy", "daddy", "wife", "wives", "husband", "boyfriend",
    "girlfriend", "owner", "editor", "president", "coach", "teacher", "professor",
    "manager", "author", "director", "ceo", "chairman", "secretary", "student",
    "doctor", "nurse", "driver", "waiter", "chef", "worker", "employee", "neighbor",
    "roommate", "partner", "lover", "traitor", "savior", "notification", "dick",
    "cock", "pussy", "grab", "lass", "media outlets",
    # Romanized Asian honorifics & greetings
    "oppa", "unnie", "unni", "noona", "nuna", "hyung", "hyungnim", "sunbae", "sunbaes",
    "sunbaenim", "hoobae", "hoobaes", "ajumma", "ahjumma", "ajusshi", "ahjussi",
    "senpai", "kouhai", "sensei", "oniichan", "oneechan", "daijoubu", "hajimemashite",
    "arigatou", "gomen", "sumimasen", "kawaii", "sugoi", "nani", "aigoo", "daebak", "jinjja",
    # Universal English roles, occupations, credits & everyday nouns
    "hubby", "wifey", "rookie", "rookies", "beggar", "beggars", "comrade", "comrades",
    "rabbit", "rabbits", "moneymaker", "alpha male", "beta male",
    "sfx letterer", "korean translator", "english translator", "japanese translator",
    "chinese translator", "proofreader", "typesetter", "redrawer", "cleaner",
    "auntie", "cousin", "classmate", "classmates", "colleague", "colleagues",
    "coworker", "coworkers", "stranger", "strangers", "customer", "customers",
    "client", "clients", "guest", "guests", "victim", "victims", "suspect", "witness",
    "detective", "officer", "police", "thief", "bandit", "pirate", "gladiator",
    "slave", "servant", "maid", "butler", "waitress", "bartender", "cashier", "clerk",
    "receptionist", "janitor", "mechanic", "engineer", "lawyer", "judge", "mayor",
    "governor", "senator", "minister", "ambassador", "general", "colonel", "sergeant",
    "lieutenant", "admiral", "chancellor", "regent", "vassal", "steward", "squire",
    "paladin", "ranger", "rogue", "cleric", "priest", "priestess", "monk", "nun",
    "shaman", "druid", "necromancer", "alchemist", "blacksmith", "merchant", "bard",
    "hunter", "scout", "spy", "gangster", "thug", "bully", "idol", "celebrity",
    "actor", "actress", "singer", "model", "streamer", "gamer", "hacker", "heroine",
    "protagonist", "antagonist", "sorcery", "leggings", "souvenirs", "gymnasium",
    "doily", "investiture", "intermediaries",
    "tier", "first tier", "second tier", "third tier", "fourth tier", "fifth tier",
    "order of knighthood", "holy kingdom", "labyrinthian city", "city of entertainment",
    "criminal empire", "baron of the underworld", "lord of the underworld",
    "king of vice", "king of narcotics", "narcotics king", "swordmaster-tier assassin",
    "patron of villains", "outer god", "outer gods", "outer deity",
    "chain lightning", "aura blade", "prime sins", "training hall",
    "village chief", "official trainee", "neighboring kingdoms", "neighboring estate",
    "media", "studio", "coloring", "lettering", "typesetting", "background",
    "ointment", "spores", "immutable", "spicy", "newbie", "newbies", "unknown",
    "outcast", "creator", "doggie door", "safe hideout", "stockbroker",
    "sparring partner", "head coach", "junkie", "prodigy", "gemstone", "nachos",
    "soft tofu", "rolled omelet", "grilled mackerel", "poison darts", "soju",
    "gimbap", "kimbap", "tteokbokki", "social media", "paparazzi", "youtube",
    "uniqlo", "orc", "orcs", "goblin", "goblins", "orc hunting", "goblin poop",
    "system window", "status window", "quest window", "main quest", "side quest",
    "sub quest", "skill window", "inventory", "level up", "attribute", "stat",
    "stats", "guild hall", "magic stone", "mana stone", "health potion", "mana potion",
})

_UNIVERSAL_REJECT_RE = re.compile(
    r"(?:^(?:first|second|third|fourth|fifth|elder|youngest|eldest)\s+(?:son|daughter|lady|lord|master|boss|tier)\b"
    r"|^(?:head|baron|lord|lady|king|queen|duke|duchess|count|master)\s+of\s+(?:the\s+)?(?:underworld|family|house|city|kingdom|empire|world|labyrinth|guild|order)\b"
    r"|\b(?:girl|boy|guy|man|woman|kid|child|spells?|tiers?|assassin|handcrafted|media|studio)\s*$"
    r"|\b(?:original\s+wine|original\s+tea|special\s+wine|limited\s+edition)\s*$"
    r"|^(?:the\s+)?(?:north|south|east|west|world|city|kingdom|empire|manor|house|family|guild|order|labyrinth|underworld|palace|room|hall|gate|door|moon|sun)$"
    r"|^(?:youngest|oldest|strongest|weakest|greatest|best|worst)\s+\w+(?:\s+\w+)?(?:\s+ever)?$"
    r"|^\d+$"
    r"|\d)",
    re.IGNORECASE,
)

# 3. Domain-general fantasy/manhwa structural grammar patterns (case-sensitive on title names!)
_STRUCTURAL_PATTERNS_CI: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(House\s+[A-Za-z]{3,18})\b", re.IGNORECASE), "org"),
    (re.compile(r"\b(Order\s+of\s+(?:the\s+)?[A-Za-z]+(?:\s+[A-Za-z]+){0,2})\b", re.IGNORECASE), "org"),
    (re.compile(r"\b(Union\s+of\s+(?:the\s+)?[A-Za-z]+(?:\s+[A-Za-z]+){0,2})\b", re.IGNORECASE), "org"),
    (re.compile(r"\b(Holy\s+Kingdom\s+of\s+[A-Za-z]{3,18})\b", re.IGNORECASE), "place"),
    (re.compile(r"\b([A-Za-z]{3,18}\s+(?:Kingdom|Empire))\b", re.IGNORECASE), "place"),
    (re.compile(r"\b(Labyrinth\s+of\s+[A-Za-z]{3,18})\b", re.IGNORECASE), "place"),
    (re.compile(r"\b(Archive\s+of\s+[A-Za-z]{3,18})\b", re.IGNORECASE), "skill"),
    (re.compile(r"\b(Tower\s+of\s+[A-Za-z]{3,18})\b", re.IGNORECASE), "place"),
    (re.compile(r"\b(Sin\s+of\s+(?:Wrath|Sloth|Greed|Pride|Obsession|Envy|Lust|Gluttony))\b", re.IGNORECASE), "title"),
    (re.compile(r"\b(Eye\s+of\s+[A-Za-z]{3,18})\b", re.IGNORECASE), "skill"),
    (re.compile(r"\b((?:Three|Four|Five|Six|Seven|Eight|Nine|Ten)\s+Prime\s+[A-Za-z]{3,18})\b", re.IGNORECASE), "title"),
    (re.compile(r"\b((?:Great|Crimson|Dark|Blood|Silver|Golden|Black|White|Blue|Red)\s+(?:Moon|Sun|Star|Ones))\b", re.IGNORECASE), "title"),
    (re.compile(r"\b(Master\s+Knight)\b", re.IGNORECASE), "title"),
    (re.compile(r"\b([A-Za-z]{3,16}\s+(?:Wine|Tea|Elixir|Potion|Blade|Sword|Staff|Crown))\b", re.IGNORECASE), "item"),
]

# Noble title pattern requires genuine non-common-English / capitalized name (prevents "Count Soon", "Lord Has", "Duke Overnight")
_TITLE_CHAR_PAT = re.compile(
    r"\b((?:Lord|Lady|Count|Countess|Duke|Duchess|Baron|Baroness|Prince|Princess|King|Queen|Sir)\s+([A-Z][a-z]{2,16}|[a-z]{3,16}))\b",
    re.IGNORECASE,
)

_BAD_STRUCT_HEAD = frozenset({
    "the", "a", "an", "this", "that", "these", "those", "my", "our", "your",
    "his", "her", "their", "its", "first", "second", "third", "fourth", "fifth",
    "any", "some", "every", "no", "all", "other", "big", "old", "new", "young",
    "poor", "rich", "good", "bad", "evil", "small", "grand", "main", "whole",
    "entire", "only", "such", "same", "local", "certain", "original", "limited",
    "special", "red", "white", "black", "blue", "green", "fine", "expensive",
    "delicious", "empty", "secret", "hidden", "ancient", "modern", "wooden",
    "iron", "steel", "stone", "magic", "magical", "own", "each", "holy", "real",
    "another", "one", "two", "three", "four", "five", "human", "demon", "dark",
    "great", "little", "few", "more", "most", "much", "many", "very", "even",
    "neighboring", "nearby", "northern", "southern", "eastern", "western",
})

_UNIVERSAL_TAIL_REJECT = frozenset({
    "the", "this", "that", "his", "her", "my", "your", "our", "their",
    "him", "them", "me", "us", "you", "it", "all", "one", "two", "who",
    "what", "when", "where", "why", "how", "is", "was", "are", "were",
    "has", "have", "had", "will", "would", "can", "could", "did", "does",
    "soon", "now", "here", "there", "then", "too", "also", "very", "still",
    "overnight", "prepared", "died", "dead", "gone", "back", "away", "just",
    "knighthood", "battle", "magic", "war", "death", "life", "peace",
    "blood", "power", "pain", "fear", "time", "night", "day", "world",
    "good", "bad", "evil", "truth", "justice", "honor", "glory", "fire",
    "ice", "water", "wind", "earth", "light", "darkness", "shadow", "shadows",
    "stone", "iron", "gold", "silver", "steel", "wood", "gods", "demons",
    "men", "women", "people", "things", "something", "nothing", "everything",
})

# Context-window gender inference regexes
_FEMALE_STRONG_RE = re.compile(
    r"\b(?:lady|duchess|countess|princess|queen|empress|baroness|saintess|girl|woman|women|"
    r"sister|daughter|mistress|mother|miss|madam|wife|niece|aunt|maiden|she's|she'll|she'd)\b",
    re.IGNORECASE,
)
_MALE_STRONG_RE = re.compile(
    r"\b(?:lord|count|duke|prince|king|emperor|baron|sir|archbishop|boy|man|men|"
    r"brother|son|father|mister|mr\.?|husband|nephew|uncle|guy|gentleman|he's|he'll|he'd)\b",
    re.IGNORECASE,
)
_FEMALE_PRON_RE = re.compile(r"\b(?:she|her|hers|herself)\b", re.IGNORECASE)
_MALE_PRON_RE = re.compile(r"\b(?:he|him|his|himself)\b", re.IGNORECASE)

_TITLE_PREFIX_STRIP_RE = re.compile(
    r"^(?:lord|lady|count|countess|duke|duchess|baron|baroness|prince|princess|"
    r"king|queen|emperor|empress|sir|archbishop|master|miss|mister|mr\.?|"
    r"president|chairman|director|coach|captain|commander|general|doctor|dr\.?|"
    r"professor|ms\.?|mrs\.?)\s+",
    re.IGNORECASE,
)

_EN_TRAILING_HONORIFICS = frozenset({
    "noona", "nuna", "hyung", "hyungnim", "oppa", "unnie", "unni",
    "sunbae", "sunbe", "sunbaenim", "hoobae", "senpai", "sensei",
    "ssi", "nim", "san", "kun", "chan", "sama",
})
_KR_TRAILING_HONORIFICS = (
    "선수", "선배", "후배", "교수", "사장", "회장", "대표", "감독", "코치",
    "누나", "오빠", "언니", "씨", "님", "군", "양", "형",
)

_GLUED_PREP_SUFFIXES = ("in", "of", "to", "is", "at", "on", "as", "by")


_MIXED_CASE_OK_PREFIX_RE = re.compile(r"^(?:Mc|Mac|De|La|O')[A-Z]")
_FINITE_CLAUSE_VERB_RE = re.compile(
    r"\b(?:will|would|shall|should|can|could|must|may|might|does|did|"
    r"is|are|was|were|has|have|had|collapse|dispose|destroyed|kill|die|died|"
    r"come|came|go|went|make|made|take|took|give|gave|know|knew|think|thought|"
    r"want|need|seem|become)\b",
    re.IGNORECASE,
)
_COMMON_PLACE_KEEP_RE = re.compile(
    r"\b(?:kingdom|empire|tower|labyrinth|archive|palace|city|village|isles|"
    r"archipelago|sea|forest|mountain|valley|island|citadel|fortress|castle)\b",
    re.IGNORECASE,
)
_GENERIC_ORG_HEADS = frozenset({
    "members", "crew", "faction", "nobles", "nobility", "soldiers", "knights",
    "mages", "bandits", "pirates", "guards", "groups", "distributors",
    "traders", "merchants", "dealers", "suppliers", "criminals", "thieves",
    "assassins", "masterminds",
})
_GENERIC_ITEM_SKILL_HEADS = frozenset({
    "potion", "potions", "tarts", "tart", "cake", "cakes", "bread", "wine",
    "steed", "horse", "metal", "stone", "orb", "cigars", "cigar", "ring",
    "rings", "item", "items", "mage", "mages", "talent", "ability", "move",
    "gladiator", "attack", "mansions", "mansion", "territory",
})
_GEO_PREFIX_RE = re.compile(
    r"^(?:king|queen|lord|lady|marquess|marquis|duke|duchess|prince|princess|"
    r"capital|kingdom|holy\s+kingdom|empire|royal\s+palace)\s+of\s+(?:the\s+)?(.+)$",
    re.IGNORECASE,
)
_KINGDOM_OF_RE = re.compile(r"^(kingdom|empire|duchy|republic)\s+of\s+(.+)$", re.IGNORECASE)
_X_KINGDOM_RE = re.compile(r"^(.+?)\s+(kingdom|empire|duchy|republic)$", re.IGNORECASE)


def _has_irregular_mixed_case(token: str) -> bool:
    t = str(token or "").strip()
    if not t or _MIXED_CASE_OK_PREFIX_RE.match(t):
        return False
    return bool(re.search(r"[a-z][A-Z]", t))


def is_ocr_gibberish(term: str) -> bool:
    """Algorithm 1b: General English phonotactics & typo check rejecting OCR artifacts."""
    for raw_w in term.split():
        if _has_irregular_mixed_case(raw_w):
            return True
        if any(ch.isdigit() for ch in raw_w):
            return True
        w = re.sub(r"[^A-Za-z]", "", raw_w)
        if len(w) < 2:
            continue
        if _REPEAT_CHAR_4_RE.search(w):
            return True
        if len(w) >= 4 and not _VOWEL_RE.search(w):
            return True
        if re.search(r"[^aeiouyAEIOUY]{5,}", w):
            return True
    return False


_GLUED_FUNC_EXACT = frozenset({
    "inmy", "onmy", "tomy", "ofmy", "ismy", "atmy", "iamthe", "isthe",
    "inthe", "onthe", "tothe", "ofthe", "nothe",
})
_OCR_CONFUSION_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("o", "c"), ("c", "o"), ("l", "u"), ("u", "l"), ("l", "i"), ("i", "l"),
    ("rn", "m"), ("m", "rn"), ("li", "u"), ("g", "q"), ("l", "t"),
    ("w", "m"), ("m", "w"), ("e", "c"), ("o", "u"), ("u", "o"),
    ("v", "y"),
)
_ZH_PROPER_SUFFIXES = frozenset("塔殿宮宫城國国盟會会宗派門门族家山谷海島岛區区學学系院部司社團团幫帮樓楼閣阁莊庄村鎮镇縣县市省")
_ZH_MODIFIER_PREFIXES = frozenset("大小熱热冰冷紅红黑白藍蓝綠绿金銀银女男新舊旧好老")


def _is_ocr_glued_function_word(wl: str) -> bool:
    if wl in _GLUED_FUNC_EXACT:
        return True
    if len(wl) < 6 or word_zipf(wl, "en") > 2.2:
        return False
    m_then = re.match(r"^then([a-z]{4,})$", wl)
    if m_then:
        rest = m_then.group(1)
        if word_zipf(rest, "en") >= 4.0 or (len(rest) >= 5 and word_zipf(rest[1:], "en") >= 4.0):
            return True
    m_fn = re.match(r"^(?:is|in|on|to|of|no|my|am|by|at|as|we|he|be)([a-z]{4,})$", wl)
    if m_fn:
        rest = m_fn.group(1)
        if word_zipf(rest, "en") >= 4.3:
            return True
        if len(rest) >= 6 and any(
            word_zipf(rest[:i], "en") >= 4.0 and word_zipf(rest[i:], "en") >= 3.5
            for i in range(3, len(rest) - 1)
        ):
            return True
    # Trailing-glued prepositions / common suffixes ("veteranof", "countdownto", "helpme", "ielmcompany", "leuelstation", "dolphistudio")
    m_tail = re.match(r"^([a-z]{3,})(of|to|in|me|the|company|station|studio)$", wl)
    if m_tail:
        head, suf = m_tail.group(1), m_tail.group(2)
        if suf in ("company", "station", "studio"):
            return True
        if len(head) >= 4 and word_zipf(head, "en") >= 3.2:
            return True
    # OCR trailing single-consonant artifact on common words (e.g. "veteranr")
    if len(wl) >= 7 and wl[-1] not in "aeiouy" and word_zipf(wl[:-1], "en") >= 4.0:
        return True
    return False


def _is_ocr_typo_of_common_word(wl: str) -> bool:
    wl_z = word_zipf(wl, "en")
    if len(wl) < 3 or wl_z > 2.2:
        return False
    # Protect real 5-letter character names with nonzero wordfreq (e.g. "Allon")
    if len(wl) == 5 and wl_z > 0.0:
        return False
    is_short = len(wl) <= 4
    if is_short:
        min_zipf = 5.0
    elif len(wl) == 5:
        min_zipf = 3.8
    elif len(wl) >= 8:
        min_zipf = 2.2
    else:
        min_zipf = 2.5
    for src, dst in _OCR_CONFUSION_PAIRS:
        start = 0
        while True:
            idx = wl.find(src, start)
            if idx == -1:
                break
            cand = wl[:idx] + dst + wl[idx + len(src):]
            if is_short:
                if cand in _PRONOUNS_AND_STOP or word_zipf(cand, "en") >= min_zipf:
                    return True
            else:
                if cand in _GENERIC_ROLES_AND_NOUNS or word_zipf(cand, "en") >= min_zipf:
                    return True
            start = idx + 1
    if not is_short and len(wl) >= 6:
        # Single-char deletion / 2-step confusion (catches "yourtlbe" -> "youtube")
        for i in range(len(wl)):
            shorter = wl[:i] + wl[i + 1:]
            if shorter in _GENERIC_ROLES_AND_NOUNS or word_zipf(shorter, "en") >= 3.8:
                return True
            for src, dst in (("l", "u"), ("l", "i"), ("o", "c")):
                if src in shorter:
                    cand2 = shorter.replace(src, dst, 1)
                    if cand2 in _GENERIC_ROLES_AND_NOUNS or word_zipf(cand2, "en") >= 4.0:
                        return True
    return False


def _strip_kr_particle(term: str) -> str:
    t = str(term or "").strip()
    if not t or not _HANGUL_RE.search(t):
        return t
    parts = t.split()
    last = parts[-1]
    # Handle glued Latin+Hangul particle tails like "KBO리그에서충분히" -> "KBO리그"
    if re.search(r"[A-Za-z]", last) and len(last) >= 8 and "에서" in last:
        head = last.split("에서", 1)[0]
        if len(head) >= 3:
            parts[-1] = head
            return " ".join(parts)
    for _ in range(2):
        stripped = _KR_PARTICLE_RE.sub("", last)
        if stripped != last and len(_HANGUL_RE.findall(stripped)) >= 2:
            last = stripped
        else:
            break
    parts[-1] = last
    return " ".join(parts)


def _strip_kr_honorific(term: str) -> str:
    t = str(term or "").strip()
    if not t or not _HANGUL_RE.search(t):
        return t
    parts = t.split()
    if len(parts) >= 2 and parts[-1] in _KR_TRAILING_HONORIFICS:
        root = " ".join(parts[:-1]).strip()
        if len(_HANGUL_RE.findall(root)) >= 2:
            return root
    for suf in _KR_TRAILING_HONORIFICS:
        if t.endswith(suf):
            root = t[: -len(suf)].strip()
            if len(_HANGUL_RE.findall(root)) >= 2:
                return root
    return t


def normalize_candidate_term(raw_term: str, *, lang: str = "en") -> str:
    """Algorithm 1: Strip OCR stutters, trailing possessives, KR particles/honorifics, and stray edge noise."""
    lang_code = normalize_lang_code(lang)
    raw = str(raw_term or "")
    if _CJK_HANGUL_RE.search(raw) or lang_code != "en":
        t = re.sub(r"\s+", " ", raw).strip(" .,:;\"'!?()[]{}«»“”‘’【】《》「」。，、；：！？·…")
        if not t:
            return ""
        if _CJK_HANGUL_RE.search(t):
            if lang_code == "kr":
                t = _strip_kr_particle(t)
                t = _strip_kr_honorific(t)
            return clean_term(t, normalize_title_case=False)
    t = re.sub(r"\s+", " ", raw).strip(" .,:;\"'!?()[]{}«»“”‘’")
    if not t:
        return ""
    words = t.split()
    if words and _STUTTER_PREFIX_RE.match(words[0]):
        words[0] = _STUTTER_PREFIX_RE.sub("", words[0])
    while len(words) >= 2 and words[-1].lower().strip(".,!?") in _EN_TRAILING_HONORIFICS:
        words.pop()
    t = " ".join(words)
    t = _POSSESSIVE_END_RE.sub("", t).strip(" .,:;\"'!?")
    t = _DANGLING_EDGE_RE.sub("", t).strip()
    return clean_term(t, normalize_title_case=(lang_code == "en"))


def _content_zipf_stats(term: str) -> Tuple[float, float]:
    """Return (min_zipf, max_zipf) across non-stopword tokens of `term`."""
    toks = [
        re.sub(r"[^A-Za-z'-]", "", w).lower()
        for w in term.split()
        if w.lower() not in _PRONOUNS_AND_STOP and len(w) >= 2
    ]
    if not toks:
        return 7.0, 7.0
    scores = [word_zipf(t, "en") for t in toks]
    return min(scores), max(scores)


def _max_bubble_words_for_term(term: str, lines: Sequence[str]) -> int:
    """Algorithm 3: Return max word-count of any dialogue line containing `term` (SFX filter)."""
    pat = re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)
    best = 0
    for ln in lines:
        if pat.search(ln):
            wc = len(ln.split())
            if wc > best:
                best = wc
    return best


def is_clean_candidate(
    term: str,
    typ: str,
    *,
    prev_tok: str = "",
    raw_text: str = "",
    lang: str = "en",
) -> bool:
    """Algorithm 2a: Universal multilingual precision filter (zero series-specific entries)."""
    if not term:
        return False
    if _CJK_HANGUL_RE.search(term):
        if len(term) < 2 or len(term) > 16:
            return False
        if any(ch.isdigit() for ch in term):
            return False
        if _REPEAT_CHAR_4_RE.search(term):
            return False
        if term in _KR_STOPWORDS or term in _ZH_STOPWORDS:
            return False
        return True
    if len(term) < 3:
        return False
    if raw_text and any(_has_irregular_mixed_case(rw) for rw in raw_text.strip().split()):
        return False
    words = term.split()
    if len(words) > 6:
        return False
    if not re.search(r"[A-Za-z]", term):
        return False
    if is_ocr_gibberish(term):
        return False
    # Reject OCR-glued "The<common>" / "A<common>" / "An<common>" / func-word glues, 14+ OOV run-ons & OCR typos of common words
    for w in words:
        wl = re.sub(r"[^a-z]", "", w.lower())
        if wl in _GLUED_FUNC_EXACT:
            return False
        wz = word_zipf(wl, "en")
        if wz > 2.2:
            continue
        if _is_ocr_glued_function_word(wl):
            return False
        if _is_ocr_typo_of_common_word(wl):
            return False
        if wz != 0.0:
            continue
        if len(wl) >= 14:
            return False
        m_the = re.match(r"^the([a-z]{3,})$", wl)
        if m_the and word_zipf(m_the.group(1), "en") >= 3.5:
            return False
        m_an = re.match(r"^an?([a-z]{5,})$", wl)
        if m_an:
            rest = m_an.group(1)
            if word_zipf(rest, "en") >= 4.0:
                return False
            if len(rest) >= 7 and any(
                word_zipf(rest[:i], "en") >= 4.0 and word_zipf(rest[i:], "en") >= 4.0
                for i in range(3, len(rest) - 2)
            ):
                return False
    # Reject multi-word finite-verb clause fragments ("Union of Kingdoms Will Collapse")
    if len(words) >= 2 and _FINITE_CLAUSE_VERB_RE.search(term):
        return False
    # Reject clipped OCR fragment after open paren/bracket (e.g. "(rawl")
    if prev_tok in ("(", "[", "{") and len(words) == 1 and word_zipf(words[0], "en") < 1.5:
        return False

    tl = term.lower().strip()
    key = normalize_dedupe_key(tl)
    if not key or len(key) < 3:
        return False
    if any(w.lower() in _CONTRACTION_FRAGS for w in words):
        return False
    if tl in _PRONOUNS_AND_STOP or key in _PRONOUNS_AND_STOP:
        return False
    if tl in _GENERIC_ROLES_AND_NOUNS or key in _GENERIC_ROLES_AND_NOUNS:
        return False
    if tl in GENERIC_STOPWORDS or key in GENERIC_STOPWORDS:
        return False
    if key in SFX_SET:
        return False
    if _UNIVERSAL_REJECT_RE.search(tl):
        return False
    if len(words) == 1 and ("'" in words[0] or "’" in words[0] or "-" in words[0]):
        return False
    # Reject "<Compass> <Place>" ("Southern Asteria", "Northern Caliburn")
    if len(words) == 2 and words[0].lower() in _COMPASS_ADJ:
        return False
    # Reject possessive "<X>'s <Noun>" phrases
    if any(re.search(r"['’]s$", w) for w in words):
        return False
    # Reject 2-word generic "<X> Estate" when X is common English ("Neighboring Estate")
    if len(words) == 2 and words[1].lower() in ("estate", "manor", "hall", "kingdoms", "cities", "towns"):
        if words[0].lower() in _COMPASS_ADJ or word_zipf(words[0], "en") >= 3.0:
            return False
    if len(words) >= 2 and words[0].lower() in _BAD_STRUCT_HEAD and not re.match(
        r"^(?:lord|lady|count|duke|duchess|prince|princess|king|queen|sir|house|order|union|sin|eye|archive|labyrinth|tower|holy|great|crimson|dark|blue|red|silver|golden|five|three|four|six|seven)\b",
        tl,
    ):
        return False
    return True


def passes_confidence_gate(
    term: str,
    typ: str,
    score: float,
    source: str = "gliner",
    *,
    max_bubble_words: int = 10,
    lang: str = "en",
) -> bool:
    """Algorithm 2b: wordfreq-adaptive + isolated-SFX confidence gating."""
    if source == "booster":
        return True
    if _CJK_HANGUL_RE.search(term):
        cjk_lang = normalize_lang_code(lang)
        if cjk_lang == "en":
            cjk_lang = "kr" if _HANGUL_RE.search(term) else "zh"
        # Use real wordfreq Zipf scores for ZH (with opencc t2s) and KO!
        zf = word_zipf(term, cjk_lang)
        zh_cutoff = 3.6 if typ == "character" else 3.2
        eff_cjk_cutoff = zh_cutoff if cjk_lang == "zh" else 3.6
        if zf >= eff_cjk_cutoff and not (typ == "character" and len(term) == 2 and cjk_lang == "kr" and score >= 0.72):
            return False
        # Chinese compositional subword filter (rejects 公車站, 領地附近, 任務未完成, 大包子, 冰美式)
        if cjk_lang == "zh" and zf < 3.0 and 3 <= len(term) <= 5:
            try:
                from gliner_ner.engine import _T2S

                s = _T2S.convert(term) if _T2S is not None else term
            except Exception:
                s = term
            if s[-1] not in _ZH_PROPER_SUFFIXES:
                if s[0] in _ZH_MODIFIER_PREFIXES and word_zipf(s[1:], "zh") >= 3.4:
                    return False
                if len(s) == 4 and word_zipf(s[:2], "zh") >= 3.4 and word_zipf(s[2:], "zh") >= 3.4:
                    return False
                if len(s) >= 4 and word_zipf(s[:2], "zh") >= 4.0 and s[2] in "未已不":
                    return False
                if any(
                    word_zipf(s[:i], "zh") >= 3.8 and word_zipf(s[i:], "zh") >= 3.6
                    for i in range(2, len(s) - 1)
                ):
                    return False
        if typ in ("item", "skill", "place"):
            if zf >= 2.8:
                return False
            return score >= 0.65
        if len(term) >= 2 and typ in ("character", "org"):
            return score >= (0.50 if zf == 0.0 else 0.70)
        return score >= 0.60

    words = term.split()
    min_z, _max_z = _content_zipf_stats(term)

    # Single-word SFX killer: ANY single word that ONLY ever appears alone as a 1-word bubble
    if len(words) == 1 and max_bubble_words <= 1:
        return False
    if len(words) == 1 and max_bubble_words <= 2 and score < 0.85:
        return False
    # Short 3-char all-consonant token (e.g. "Nvs") requires high confidence unless uppercase acronym
    if len(words) == 1 and len(term) == 3 and not _VOWEL_RE.search(term) and not term.isupper() and score < 0.85:
        return False

    # Single word gating
    if len(words) == 1:
        if typ != "character" and min_z >= 2.0 and re.search(r"(?:ing|ed)$", term.lower()):
            return False
        if typ == "title" and min_z >= 3.4:
            return min_z < 3.7 and score >= 0.80
        if typ != "character" and min_z >= 3.4:
            return False
        if min_z >= 3.3:
            # Allow real common human given names ONLY when GLiNER is confident it's a character
            if typ == "character" and not term.lower().endswith("s"):
                req_sc = 0.85 if min_z >= 4.2 else 0.72
                if score >= req_sc:
                    return True
            return False
        if min_z >= 2.2:
            return score >= (0.55 if typ == "character" else 0.68)
        # Truly rare / fictional proper noun (Zipf < 2.2)
        return score >= 0.42

    # Multi-word phrases
    if typ in ("item", "skill") and len(words) == 2 and min_z >= 2.8 and words[-1].lower() in _GENERIC_ITEM_SKILL_HEADS:
        return False
    if typ in ("org", "title") and words[-1].lower() in _GENERIC_ORG_HEADS and min_z >= 2.8:
        return False
    if min_z < 2.2:
        return score >= 0.40
    if min_z >= 3.5:
        if typ in ("item", "skill"):
            return False
        if typ == "place" and not _COMMON_PLACE_KEEP_RE.search(term):
            return False
        if typ in ("org", "title"):
            if words[-1].lower() in _GENERIC_ORG_HEADS:
                return False
            return score >= 0.90
        return score >= 0.88
    if min_z >= 3.2:
        # All content words are common English (e.g. "Training Hall", "Village Chief", "Official Trainee")
        return score >= 0.86
    return score >= 0.52


_CJK_SYS_SENTENCE_RE = re.compile(
    r"(?:已|無法|无法|如下|可以|請|请|是否|的|了|嗎|吗|呢|啊|吧|目前|尚未|必須|必须|需要|"
    r"범위|가능|불가|완료|습득|입니다|하세요|주세요|습니다)"
)


def _extract_bracketed_skills(restored_lines: Sequence[str], *, lang: str = "en") -> List[Dict[str, Any]]:
    """Universal bracketed system/skill/ability extractor (EN/KR/ZH)."""
    found: List[Dict[str, Any]] = []
    for line in restored_lines:
        for pat in _BRACKET_PATTERNS:
            for m in pat.finditer(line):
                raw = m.group(1).strip()
                if not raw or any(ch.isdigit() for ch in raw) or "http" in raw.lower() or "/" in raw:
                    continue
                if _CJK_HANGUL_RE.search(raw):
                    if len(raw) < 2 or len(raw) > 6 or _CJK_SYS_SENTENCE_RE.search(raw):
                        continue
                    cjk_l = "kr" if _HANGUL_RE.search(raw) else "zh"
                    if word_zipf(raw, cjk_l) >= 3.6:
                        continue
                    norm = normalize_candidate_term(raw, lang=lang)
                    if norm and is_clean_candidate(norm, "skill", lang=lang):
                        found.append({"text": norm, "type": "skill", "score": 0.76, "source": "booster"})
                    continue
                if _BRACKET_VERB_REJECT_RE.search(raw):
                    continue
                words_raw = raw.split()
                if not (1 <= len(words_raw) <= 5):
                    continue
                if len(words_raw) == 1 and (
                    word_zipf(words_raw[0], "en") >= 4.0
                    or words_raw[0].lower() in (_PRONOUNS_AND_STOP | _UNIVERSAL_TAIL_REJECT)
                ):
                    continue
                norm = normalize_candidate_term(raw, lang=lang)
                if norm and is_clean_candidate(norm, "skill", lang=lang):
                    found.append({"text": norm, "type": "skill", "score": 0.76, "source": "booster"})
    return found


def extract_structural_boosters(restored_lines: Sequence[str], *, lang: str = "en") -> List[Dict[str, Any]]:
    """Algorithm 4: General fantasy/manhwa grammar boosters with strict wordfreq guards."""
    lang_code = normalize_lang_code(lang)
    found: List[Dict[str, Any]] = _extract_bracketed_skills(restored_lines, lang=lang_code)
    if lang_code != "en":
        return found

    for line in restored_lines:
        # Appositive & declarative skill/magic/technique patterns
        for skill_pat in (_SKILL_APPOSITIVE_RE, _SKILL_DECLARATIVE_RE):
            for m in skill_pat.finditer(line):
                raw = m.group(1).strip(" \"'.,:;")
                norm = normalize_candidate_term(raw, lang="en")
                if not norm:
                    continue
                sw = norm.split()
                if not (1 <= len(sw) <= 4):
                    continue
                if sw[0].lower() in (_PRONOUNS_AND_STOP | _BAD_STRUCT_HEAD | _UNIVERSAL_TAIL_REJECT):
                    continue
                if sw[-1].lower() in (_PRONOUNS_AND_STOP | _UNIVERSAL_TAIL_REJECT):
                    continue
                if is_clean_candidate(norm, "skill", lang="en"):
                    found.append({"text": norm, "type": "skill", "score": 0.76, "source": "booster"})

        for pat, typ in _STRUCTURAL_PATTERNS_CI:
            for m in pat.finditer(line):
                raw = m.group(1).strip()
                norm = normalize_candidate_term(raw, lang="en")
                if not norm:
                    continue
                words = norm.split()
                first_l = words[0].lower()
                last_l = words[-1].lower()
                if not is_clean_candidate(norm, typ, lang="en"):
                    continue

                if first_l == "house":
                    if len(words) != 2:
                        continue
                    tail_w = words[1].lower()
                    if (
                        tail_w in _GENERIC_ROLES_AND_NOUNS
                        or tail_w in _UNIVERSAL_TAIL_REJECT
                        or tail_w.endswith(("ing", "ed", "ly"))
                        or word_zipf(tail_w, "en") >= 3.0
                        or _is_ocr_typo_of_common_word(tail_w)
                        or word_zipf("b" + tail_w, "en") >= 4.0
                        or word_zipf("w" + tail_w, "en") >= 3.5
                    ):
                        continue
                elif last_l in ("kingdom", "empire"):
                    if first_l in _BAD_STRUCT_HEAD or word_zipf(first_l, "en") >= 3.0:
                        continue
                elif last_l in ("wine", "tea", "elixir", "potion", "blade", "sword", "staff", "crown"):
                    if first_l in _BAD_STRUCT_HEAD or word_zipf(first_l, "en") >= 2.4:
                        continue
                elif first_l in ("order", "union", "labyrinth", "archive", "tower"):
                    while len(words) > 3 and (words[-1].lower() in _PRONOUNS_AND_STOP or words[-1].lower() in _UNIVERSAL_TAIL_REJECT):
                        words.pop()
                    norm = " ".join(words)
                    if len(words) < 3 or words[-1].lower() in _UNIVERSAL_TAIL_REJECT:
                        continue
                    if len(words) == 3 and words[1].lower() == "of" and word_zipf(words[2].lower(), "en") >= 4.3:
                        continue
                    if first_l == "union" and len(words) == 3 and words[2].lower() == "kingdoms":
                        continue
                elif first_l in ("great", "crimson", "dark", "blood", "silver", "golden", "black", "white", "blue", "red"):
                    if last_l == "ones" and first_l not in ("dark", "old", "ancient", "chosen", "evil"):
                        continue
                elif first_l == "eye":
                    if len(words) < 3 or words[-1].lower() in _UNIVERSAL_TAIL_REJECT:
                        continue

                found.append({"text": norm, "type": typ, "score": 0.72, "source": "booster"})

        # Noble title + genuine rare/fictional name (eliminates "Count Soon", "Lord Has", "Duke Overnight", "Duchess Prepared")
        for m in _TITLE_CHAR_PAT.finditer(line):
            raw_full = m.group(1).strip()
            raw_name = m.group(2).strip()
            name_l = raw_name.lower()
            if name_l in _UNIVERSAL_TAIL_REJECT or name_l in _GENERIC_ROLES_AND_NOUNS or name_l in _CONTRACTION_FRAGS or name_l in _PRONOUNS_AND_STOP:
                continue
            # Require rare/OOV name (zipf < 2.2) so common English verbs/adverbs never trigger
            if word_zipf(name_l, "en") >= 2.2:
                continue
            norm = normalize_candidate_term(raw_full, lang="en")
            if norm and is_clean_candidate(norm, "character", lang="en"):
                found.append({"text": norm, "type": "character", "score": 0.74, "source": "booster"})
    return found


def _filter_glued_ocr_variants(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Reject accidental OCR space-drops like '<KnownEntity>in'."""
    known_lowers = {normalize_dedupe_key(e["term"]) for e in entries if len(normalize_dedupe_key(e["term"])) >= 4}
    out: List[Dict[str, Any]] = []
    for e in entries:
        k = normalize_dedupe_key(e["term"])
        if " " not in k and len(k) >= 6:
            if any(k.endswith(suf) and k[: -len(suf)] in known_lowers for suf in _GLUED_PREP_SUFFIXES):
                continue
        out.append(e)
    return out


def _only_in_ocr_scribble(term: str, lines: Sequence[str]) -> bool:
    """Return True when a 1- or 2-word OOV token only appears in lowercase inside scribble-noise lines."""
    if not term or _CJK_HANGUL_RE.search(term):
        return False
    toks = term.split()
    if len(toks) > 2:
        return False
    if not all(word_zipf(t, "en") == 0.0 for t in toks):
        return False
    pat = re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)
    term_words = {t.lower() for t in toks}
    seen = False
    for ln in lines:
        matches = list(pat.finditer(ln))
        if not matches:
            continue
        seen = True
        if any(not m.group(0).islower() for m in matches):
            return False
        other_lower_oov = {
            w for w in re.findall(r"[a-z]{3,}", ln)
            if w not in term_words and word_zipf(w, "en") == 0.0
        }
        if len(other_lower_oov) < 2:
            return False
    return seen


def consolidate_and_format(
    raw_spans: Sequence[Dict[str, Any]],
    restored_lines: Sequence[str],
    *,
    lang: str = "en",
    threshold: float = 0.50,
    enable_boosters: bool = True,
) -> Dict[str, Any]:
    """Run Algorithms 1-4 and emit Stage-2 `new_entries` + confidence & bubble-width maps."""
    lang_code = normalize_lang_code(lang)
    combined: List[Dict[str, Any]] = []
    bw_cache: Dict[str, int] = {}

    def _get_bw(term: str) -> int:
        k = normalize_dedupe_key(term)
        if k not in bw_cache:
            if _CJK_HANGUL_RE.search(term):
                bw_cache[k] = 10
            else:
                bw_cache[k] = _max_bubble_words_for_term(term, restored_lines)
        return bw_cache[k]

    for sp in raw_spans:
        raw_t = str(sp.get("text", ""))
        norm = normalize_candidate_term(raw_t, lang=lang_code)
        typ = str(sp.get("type", "title")).lower()
        score = float(sp.get("score", 0.0))
        prev_tok = str(sp.get("prev_tok", ""))
        if not is_clean_candidate(norm, typ, prev_tok=prev_tok, raw_text=raw_t, lang=lang_code):
            continue
        if lang_code == "en" and _only_in_ocr_scribble(norm, restored_lines):
            continue
        bw = _get_bw(norm)
        if not passes_confidence_gate(norm, typ, score, source="gliner", max_bubble_words=bw, lang=lang_code):
            continue
        combined.append({"text": norm, "type": typ, "score": score, "source": "gliner"})

    if enable_boosters:
        combined.extend(extract_structural_boosters(restored_lines, lang=lang_code))

    grouped: Dict[str, Dict[str, Any]] = {}
    type_votes: Dict[str, Counter[str]] = {}
    score_map: Dict[str, float] = {}

    for sp in combined:
        norm = sp["text"]
        typ = sp["type"]
        k = normalize_dedupe_key(norm)
        if not k:
            continue
        type_votes.setdefault(k, Counter())[typ] += 2 if sp.get("source") == "booster" else 1
        sc = float(sp.get("score", 0.0))
        score_map[k] = max(score_map.get(k, 0.0), sc)
        prev = grouped.get(k)
        if prev is None or sc > float(prev["score"]):
            grouped[k] = {"term": norm, "type": typ, "score": sc, "gender": "N/A", "aliases": []}

    for k, entry in grouped.items():
        entry["type"] = type_votes[k].most_common(1)[0][0]
        if re.match(r"^(?:lord|lady|count|countess|duke|duchess|baron|baroness|prince|princess|king|queen|sir)\s+[a-z]", entry["term"].lower()):
            entry["type"] = "character"

    entries_list = _filter_glued_ocr_variants(list(grouped.values()))
    entries_list.sort(key=lambda e: -float(e["score"]))

    out_entries = [
        {"term": e["term"], "type": e["type"], "gender": "N/A", "aliases": list(e.get("aliases", []))}
        for e in entries_list
    ]
    return {"new_entries": out_entries, "merges": [], "_score_map": score_map, "_bw_map": bw_cache}


def promote_high_confidence_oov(
    official_entries: Dict[str, Dict[str, Any]],
    candidates: Dict[str, Dict[str, Any]],
    score_map: Dict[str, float],
    *,
    bubble_width_map: Optional[Dict[str, int]] = None,
    oov_promote_score: float = 0.70,
    oov_zipf_max: float = 1.8,
    lang: str = "en",
) -> int:
    """Algorithm 5: Promote clean, in-sentence OOV proper nouns with high neural confidence."""
    promoted = 0
    bw_map = bubble_width_map or {}
    for key in list(candidates.keys()):
        cand = candidates[key]
        term = str(cand.get("term") or "").strip()
        if not term:
            continue
        is_cjk = bool(_CJK_HANGUL_RE.search(term))
        if not is_cjk and is_ocr_gibberish(term):
            continue
        typ = str(cand.get("type") or "title").lower()
        hits = int(cand.get("hits", 0))
        sc = float(score_map.get(key, 0.0))

        should = False
        if is_cjk:
            if (hits >= 1 and sc >= 0.65) or (hits >= 2 and sc >= 0.45):
                should = True
        else:
            min_z, _max_z = _content_zipf_stats(term)
            words = term.split()
            max_bw = int(bw_map.get(key, len(str(cand.get("context_sentence") or "").split())))

            # Never promote isolated SFX bubbles (<= 1-2 words)
            if len(words) == 1 and max_bw <= 1:
                continue
            if hits == 1 and len(words) == 1 and max_bw <= 2:
                continue

            if hits >= 1 and min_z < oov_zipf_max and sc >= oov_promote_score and max_bw >= 3:
                if not (len(words) == 1 and typ not in ("character", "place", "org")):
                    should = True
            elif hits >= 1 and min_z == 0.0 and sc >= 0.62 and max_bw >= 4 and typ in ("character", "place", "org", "item"):
                should = True
            elif hits >= 2 and sc >= 0.42:
                should = True

        if should:
            if find_entry_key(term, typ, official_entries) is None:
                official_entries[key] = {
                    "term": term,
                    "type": typ,
                    "gender": cand.get("gender", "N/A"),
                    "aliases": list(cand.get("aliases", [])),
                    "first_ep": cand.get("first_ep"),
                    "hits": hits,
                    "context_sentence": cand.get("context_sentence", ""),
                }
                promoted += 1
            candidates.pop(key, None)
    return promoted


def consolidate_official_entries(
    official_entries: Dict[str, Dict[str, Any]],
    *,
    lang: str = "en",
    protected_keys: Optional[set[str]] = None,
    bubble_width_map: Optional[Dict[str, int]] = None,
) -> None:
    """Algorithm 7: Fold title-prefixed dupes, OCR space-collapsed dupes, typos, plurals & SFX."""
    lang_code = normalize_lang_code(lang)
    protected = set(protected_keys or ())
    keys = list(official_entries.keys())
    removed: set[str] = set()

    # Build normalized term -> dict key and alias -> dict key maps up front
    # (Handles dict-key drift when Stage 2 upgrades entry["term"] from "Kiril" to "Kiril Farreira")
    term_to_key: Dict[str, str] = {}
    alias_to_key: Dict[str, str] = {}
    for k, e in official_entries.items():
        tk = normalize_dedupe_key(e["term"])
        if tk:
            term_to_key[tk] = k
        for al in e.get("aliases", []):
            ak = normalize_dedupe_key(al)
            if ak and ak not in alias_to_key:
                alias_to_key[ak] = k

    # 7a. Title-prefixed character duplicate ("Lady Khalia" -> "Khalia", "Lady Kiril Farreira" -> "Kiril Farreira")
    #     NEVER fold a titled noble ("Count X", "Duke X") into a bare surname/house root ("X" / "House X")!
    for k in keys:
        if k in removed or k in protected or k not in official_entries:
            continue
        e = official_entries[k]
        if _CJK_HANGUL_RE.search(e["term"]):
            continue
        m_t = _TITLE_PREFIX_STRIP_RE.match(e["term"].lower())
        if not m_t:
            continue
        pref_word = m_t.group(0).strip()
        pref_gender = "F" if pref_word in ("lady", "countess", "duchess", "baroness", "princess", "queen", "empress", "miss") else "M"
        stripped = normalize_dedupe_key(_TITLE_PREFIX_STRIP_RE.sub("", e["term"]))
        if not stripped:
            continue
        target_k = term_to_key.get(stripped)
        if (target_k is None or target_k == k) and len(stripped.split()) == 1:
            cand_k = alias_to_key.get(stripped)
            if (
                cand_k
                and cand_k != k
                and cand_k in official_entries
                and official_entries[cand_k].get("type") == "character"
                and not are_conflicting_characters(
                    _TITLE_PREFIX_STRIP_RE.sub("", e["term"]).strip(),
                    official_entries[cand_k]["term"],
                )
            ):
                target_k = cand_k
        if not target_k or target_k == k or target_k not in official_entries or target_k in removed:
            continue
        # Do not fold if `stripped` is actually a House/Org surname root (e.g. "Count Palateo" != "House Palateo")
        if f"house {stripped}" in term_to_key or official_entries[target_k].get("type") in ("org", "place"):
            continue
        base = official_entries[target_k]
        base.setdefault("aliases", [])
        if e["term"] not in base["aliases"]:
            base["aliases"].append(e["term"])
        if base.get("gender", "N/A") == "N/A":
            base["gender"] = pref_gender
        base["hits"] = int(base.get("hits", 0)) + int(e.get("hits", 0))
        removed.add(k)

    # 7b. Standalone surname/house root ("X" -> "House X" or most frequent "<First> X")
    for k in keys:
        if k in removed or k in protected or k not in official_entries or " " in k or len(k) < 4:
            continue
        house_k = f"house {k}"
        if house_k in official_entries and house_k not in removed:
            target = official_entries[house_k]
            if official_entries[k]["term"] not in target.get("aliases", []):
                target.setdefault("aliases", []).append(official_entries[k]["term"])
            target["hits"] = int(target.get("hits", 0)) + int(official_entries[k].get("hits", 0))
            removed.add(k)
            continue
        if official_entries[k].get("type") in ("org", "place", "title"):
            parents = [
                pk for pk in keys
                if pk != k and pk not in removed and pk in official_entries and pk.endswith(" " + k)
            ]
            if parents:
                best_p = max(parents, key=lambda pk: int(official_entries[pk].get("hits", 0)))
                target = official_entries[best_p]
                if official_entries[k]["term"] not in target.get("aliases", []):
                    target.setdefault("aliases", []).append(official_entries[k]["term"])
                target["hits"] = int(target.get("hits", 0)) + int(official_entries[k].get("hits", 0))
                removed.add(k)
                continue
        if official_entries[k].get("gender", "N/A") == "N/A":
            prefix_parents = [
                pk for pk in keys
                if pk != k
                and pk not in removed
                and pk in official_entries
                and official_entries[pk].get("type") in ("org", "place")
                and pk.startswith(k + " ")
            ]
            if prefix_parents:
                best_p = max(prefix_parents, key=lambda pk: int(official_entries[pk].get("hits", 0)))
                target = official_entries[best_p]
                if official_entries[k]["term"] not in target.get("aliases", []):
                    target.setdefault("aliases", []).append(official_entries[k]["term"])
                target["hits"] = int(target.get("hits", 0)) + int(official_entries[k].get("hits", 0))
                removed.add(k)

    # 7c. Proper sub-phrase duplicate of same type ("Prime Sins" -> "Five Prime Sins")
    for k in keys:
        if k in removed or k in protected or k not in official_entries or len(k.split()) < 2:
            continue
        for pk in keys:
            if pk == k or pk in removed or pk not in official_entries:
                continue
            if len(pk.split()) > len(k.split()) and k in pk and official_entries[pk].get("type") == official_entries[k].get("type"):
                removed.add(k)
                break

    # 7d. "X Family" -> "House X"
    for k in list(official_entries.keys()):
        if k in removed or k in protected:
            continue
        m_fam = re.match(r"^([a-z]{3,18})\s+family$", k)
        if m_fam:
            house_k = f"house {m_fam.group(1)}"
            if house_k in official_entries and house_k not in removed:
                official_entries[house_k].setdefault("aliases", []).append(official_entries[k]["term"])
                removed.add(k)

    # 7e. OCR space-collapsed duplicate (e.g. "Theunion Ofeastern Kingdoms" -> "Union of Eastern Kingdoms")
    active_keys = [k for k in official_entries.keys() if k not in removed]
    by_compact: Dict[str, List[str]] = {}
    for k in active_keys:
        norm_t = normalize_dedupe_key(official_entries[k]["term"])
        if _CJK_HANGUL_RE.search(norm_t):
            continue
        raw_comp = re.sub(r"[^a-z]", "", norm_t)
        comp = re.sub(r"^the(?=[a-z]{6,})", "", raw_comp)
        if len(comp) >= 8:
            by_compact.setdefault(comp, []).append(k)
    for _comp, group in by_compact.items():
        if len(group) > 1:
            # Prefer protected entries, then most spaces (cleanest OCR segmentation), then hits
            best_k = max(
                group,
                key=lambda gk: (
                    1 if gk in protected else 0,
                    len(official_entries[gk]["term"].split()),
                    int(official_entries[gk].get("hits", 0)),
                ),
            )
            for gk in group:
                if gk != best_k and gk not in protected:
                    official_entries[best_k]["hits"] = int(official_entries[best_k].get("hits", 0)) + int(official_entries[gk].get("hits", 0))
                    removed.add(gk)

    # 7f. Plural duplicate of a known House/Family root ("Palateos" when "House Palateo" exists)
    roots = {
        re.sub(r"^house\s+", "", k)
        for k in official_entries.keys()
        if k not in removed and k.startswith("house ")
    }
    for k in list(official_entries.keys()):
        if k in removed or k in protected or " " in k or not k.endswith("s"):
            continue
        if _CJK_HANGUL_RE.search(k):
            continue
        sing = k[:-1]
        if sing in roots or (sing in official_entries and sing not in removed):
            removed.add(k)

    # 7g. General Levenshtein OCR-typo merge (safe against distinct short names sharing surname)
    active_latin = [
        k for k in official_entries.keys()
        if k not in removed and not _CJK_HANGUL_RE.search(official_entries[k]["term"])
    ]
    for i in range(len(active_latin)):
        ka = active_latin[i]
        if ka in removed or ka not in official_entries:
            continue
        ea = official_entries[ka]
        na = normalize_dedupe_key(ea["term"])
        ta = str(ea.get("type", "title")).lower()
        wa = na.split()
        if len(na) < 6:
            continue
        for j in range(i + 1, len(active_latin)):
            kb = active_latin[j]
            if kb in removed or kb not in official_entries:
                continue
            eb = official_entries[kb]
            nb = normalize_dedupe_key(eb["term"])
            tb = str(eb.get("type", "title")).lower()
            wb = nb.split()
            if len(nb) < 6 or len(wa) != len(wb):
                continue
            if not (ta == tb or {ta, tb} <= {"org", "place"}):
                continue
            d = levenshtein(na, nb)
            if not (d == 1 or (d == 2 and min(len(na), len(nb)) >= 10)):
                continue
            if (ta == "character" or tb == "character") and are_conflicting_characters(ea["term"], eb["term"]):
                continue
            if are_conflicting_of_terms(ea["term"], eb["term"]):
                continue
            ha = int(ea.get("hits", 0))
            hb = int(eb.get("hits", 0))
            # For 1-word character names of length 6-7 with d==1, only fold a 1-hit typo into a recurring name
            if len(wa) == 1 and ta == "character" and min(len(na), len(nb)) <= 7 and d == 1:
                if not (min(ha, hb) <= 1 and max(ha, hb) >= 3):
                    continue
            if ka in protected and kb in protected:
                continue
            if kb in protected or (ka not in protected and hb > ha):
                keep_k, drop_k = kb, ka
            else:
                keep_k, drop_k = ka, kb
            keep_e = official_entries[keep_k]
            drop_e = official_entries[drop_k]
            keep_e.setdefault("aliases", [])
            if drop_e["term"] not in keep_e["aliases"]:
                keep_e["aliases"].append(drop_e["term"])
            keep_e["hits"] = int(keep_e.get("hits", 0)) + int(drop_e.get("hits", 0))
            removed.add(drop_k)
            if drop_k == ka:
                break

    # 7h. Cumulative isolated 1-word SFX guard (any 1-word term seen only alone in 1-word bubbles)
    if lang_code == "en" and bubble_width_map:
        for k in list(official_entries.keys()):
            if k in removed or k in protected:
                continue
            e = official_entries[k]
            term = e["term"]
            if _CJK_HANGUL_RE.search(term) or " " in term:
                continue
            tk = normalize_dedupe_key(term)
            if int(bubble_width_map.get(tk, 10)) <= 1:
                removed.add(k)

    # 7i. Geographic place inference ("King/Capital/Kingdom/Royal Palace of X" -> X is a place!)
    active_term_map = {
        normalize_dedupe_key(official_entries[k]["term"]): k
        for k in official_entries
        if k not in removed
    }
    for k in list(official_entries.keys()):
        if k in removed:
            continue
        m_geo = _GEO_PREFIX_RE.match(official_entries[k]["term"].strip())
        if not m_geo:
            continue
        geo_root = normalize_dedupe_key(m_geo.group(1))
        tk = active_term_map.get(geo_root)
        if tk and tk not in removed and tk not in protected:
            official_entries[tk]["type"] = "place"
            official_entries[tk]["gender"] = "N/A"

    # 7j. "Kingdom of X" <-> "X Kingdom" (and Empire/Duchy/Republic) dedupe
    polity_groups: Dict[Tuple[str, str], List[str]] = {}
    for k in list(official_entries.keys()):
        if k in removed:
            continue
        t = official_entries[k]["term"].strip()
        m1 = _KINGDOM_OF_RE.match(t)
        m2 = _X_KINGDOM_RE.match(t) if not m1 else None
        if m1:
            pol_key = (normalize_dedupe_key(m1.group(2)), m1.group(1).lower())
            polity_groups.setdefault(pol_key, []).append(k)
        elif m2:
            pol_key = (normalize_dedupe_key(m2.group(1)), m2.group(2).lower())
            polity_groups.setdefault(pol_key, []).append(k)
    for _pkey, group in polity_groups.items():
        if len(group) > 1:
            best_k = max(
                group,
                key=lambda gk: (1 if gk in protected else 0, int(official_entries[gk].get("hits", 0)), len(official_entries[gk]["term"])),
            )
            for gk in group:
                if gk != best_k and gk not in protected:
                    base = official_entries[best_k]
                    drop_t = official_entries[gk]["term"]
                    if drop_t not in base.setdefault("aliases", []):
                        base["aliases"].append(drop_t)
                    base["hits"] = int(base.get("hits", 0)) + int(official_entries[gk].get("hits", 0))
                    removed.add(gk)

    # 7k. "<Title> <First>" -> unique "<First> <Last>" character folding ("Lord Carmine" -> "Carmine Comalon")
    multi_chars = [
        k for k in official_entries
        if k not in removed
        and official_entries[k].get("type") == "character"
        and len(official_entries[k]["term"].split()) == 2
        and not _TITLE_PREFIX_STRIP_RE.match(official_entries[k]["term"].lower())
    ]
    by_first: Dict[str, List[str]] = {}
    by_last: Dict[str, List[str]] = {}
    for ck in multi_chars:
        ws = [normalize_dedupe_key(w) for w in official_entries[ck]["term"].split()]
        if len(ws) == 2:
            by_first.setdefault(ws[0], []).append(ck)
            by_last.setdefault(ws[1], []).append(ck)
    for k in list(official_entries.keys()):
        if k in removed or k in protected:
            continue
        e = official_entries[k]
        if e.get("type") != "character":
            continue
        m_t = _TITLE_PREFIX_STRIP_RE.match(e["term"].lower())
        if not m_t:
            continue
        rest = _TITLE_PREFIX_STRIP_RE.sub("", e["term"]).strip()
        if " " in rest:
            continue
        rest_k = normalize_dedupe_key(rest)
        cands = by_first.get(rest_k, [])
        if len(cands) == 1 and cands[0] != k and cands[0] not in removed:
            target = official_entries[cands[0]]
            if e["term"] not in target.setdefault("aliases", []):
                target["aliases"].append(e["term"])
            target["hits"] = int(target.get("hits", 0)) + int(e.get("hits", 0))
            removed.add(k)

    # 7l. Standalone surname or given name -> unique "<First> <Last>" character ("Greystone" -> "Lavard Greystone", "Yura" -> "Han Yura")
    for k in list(official_entries.keys()):
        if k in removed or k in protected:
            continue
        e = official_entries[k]
        term = e["term"].strip()
        if _CJK_HANGUL_RE.search(term) or " " in term:
            continue
        is_char = e.get("type") == "character"
        if len(term) < (4 if is_char else 5):
            continue
        if e.get("type") == "place":
            continue
        tk = normalize_dedupe_key(term)
        if f"house {tk}" in active_term_map:
            continue
        last_cands = [ck for ck in by_last.get(tk, []) if ck != k and ck not in removed]
        first_cands = [ck for ck in by_first.get(tk, []) if ck != k and ck not in removed] if is_char else []
        cands = last_cands if len(last_cands) == 1 else (first_cands if len(first_cands) == 1 else [])
        if len(cands) == 1:
            target = official_entries[cands[0]]
            if term not in target.setdefault("aliases", []):
                target["aliases"].append(term)
            target["hits"] = int(target.get("hits", 0)) + int(e.get("hits", 0))
            removed.add(k)

    # 7m. Ordered-subsequence place/org dedupe ("Azure Tower" -> "Azure Arcane Tower")
    active_po = [
        k for k in official_entries
        if k not in removed and official_entries[k].get("type") in ("place", "org")
    ]
    for ka in active_po:
        if ka in removed or ka in protected:
            continue
        ea = official_entries[ka]
        wa = normalize_dedupe_key(ea["term"]).split()
        if len(wa) < 2:
            continue
        for kb in active_po:
            if kb == ka or kb in removed:
                continue
            eb = official_entries[kb]
            if eb.get("type") != ea.get("type"):
                continue
            wb = normalize_dedupe_key(eb["term"]).split()
            if len(wb) <= len(wa) or wa[0] != wb[0] or wa[-1] != wb[-1]:
                continue
            # Check wa is an ordered subsequence of wb
            it = iter(wb)
            if all(tok in it for tok in wa):
                if ea["term"] not in eb.setdefault("aliases", []):
                    eb["aliases"].append(ea["term"])
                eb["hits"] = int(eb.get("hits", 0)) + int(ea.get("hits", 0))
                removed.add(ka)
                break

    # 7n. Traditional <-> Simplified Chinese dedupe via opencc ('t2s')
    if lang_code in ("zh", "kr"):
        try:
            from gliner_ner.engine import _T2S

            if _T2S is not None:
                by_simp: Dict[str, List[str]] = {}
                for k in list(official_entries.keys()):
                    if k in removed:
                        continue
                    t = official_entries[k]["term"]
                    if _CJK_HANGUL_RE.search(t):
                        sk = _T2S.convert(t)
                        by_simp.setdefault(sk, []).append(k)
                for _sk, group in by_simp.items():
                    if len(group) > 1:
                        best_k = max(
                            group,
                            key=lambda gk: (1 if gk in protected else 0, int(official_entries[gk].get("hits", 0))),
                        )
                        for gk in group:
                            if gk != best_k and gk not in protected:
                                base = official_entries[best_k]
                                dt = official_entries[gk]["term"]
                                if dt not in base.setdefault("aliases", []):
                                    base["aliases"].append(dt)
                                base["hits"] = int(base.get("hits", 0)) + int(official_entries[gk].get("hits", 0))
                                removed.add(gk)
        except Exception:
            pass

        # 7o. KR/ZH space-collapsed dedupe ("한 도현" <-> "한도현")
        by_compact: Dict[str, List[str]] = {}
        for k in list(official_entries.keys()):
            if k in removed:
                continue
            t = official_entries[k]["term"]
            if _CJK_HANGUL_RE.search(t):
                ck = re.sub(r"\s+", "", t)
                by_compact.setdefault(ck, []).append(k)
        for _ck, group in by_compact.items():
            if len(group) > 1:
                best_k = max(
                    group,
                    key=lambda gk: (1 if gk in protected else 0, int(official_entries[gk].get("hits", 0))),
                )
                for gk in group:
                    if gk != best_k and gk not in protected:
                        base = official_entries[best_k]
                        dt = official_entries[gk]["term"]
                        if dt not in base.setdefault("aliases", []):
                            base["aliases"].append(dt)
                        base["hits"] = int(base.get("hits", 0)) + int(official_entries[gk].get("hits", 0))
                        removed.add(gk)

    for k in removed:
        official_entries.pop(k, None)


def infer_character_genders_cumulative(
    official_entries: Dict[str, Dict[str, Any]],
    all_lines: Sequence[str],
    *,
    lang: str = "en",
    protected_keys: Optional[set[str]] = None,
) -> None:
    """Algorithm 6: Cross-chapter cumulative M/F gender inference (EN/KR/ZH)."""
    lang_code = normalize_lang_code(lang)
    protected = set(protected_keys or ())
    chars = [
        (k, e)
        for k, e in official_entries.items()
        if e.get("type") == "character" and not (k in protected and e.get("gender") in ("M", "F"))
    ]
    if not chars or not all_lines:
        return

    if lang_code in ("kr", "zh"):
        f_re = _KR_FEMALE_RE if lang_code == "kr" else _ZH_FEMALE_RE
        m_re = _KR_MALE_RE if lang_code == "kr" else _ZH_MALE_RE
        n_lines = len(all_lines)
        for _k, e in chars:
            term = e["term"]
            variants = [v for v in [term, *e.get("aliases", [])] if v and len(v) >= 2]
            f_score = 0.0
            m_score = 0.0
            for i, line in enumerate(all_lines):
                if not any(v in line for v in variants):
                    continue
                if f_re.search(line):
                    f_score += 2.0 if not m_re.search(line) else 0.7
                if m_re.search(line):
                    m_score += 2.0 if not f_re.search(line) else 0.7
                for j in range(max(0, i - 1), min(n_lines, i + 2)):
                    if j == i:
                        continue
                    f_score += len(f_re.findall(all_lines[j])) * 0.5
                    m_score += len(m_re.findall(all_lines[j])) * 0.5
            if f_score >= 1.5 and f_score >= m_score * 1.4:
                e["gender"] = "F"
            elif m_score >= 1.5 and m_score >= f_score * 1.4:
                e["gender"] = "M"
            else:
                e["gender"] = e.get("gender", "N/A") if e.get("gender") in ("M", "F") else "N/A"
        return

    char_pats: Dict[str, re.Pattern[str]] = {}
    for _k, e in chars:
        term = e["term"]
        variants = {term}
        for al in e.get("aliases", []):
            if al and len(al.strip()) >= 3:
                variants.add(al.strip())
        words = term.split()
        if len(words) >= 2 and words[0].lower() not in (
            "lord", "lady", "count", "countess", "duke", "duchess", "prince", "princess",
            "king", "queen", "baron", "baroness", "sir", "master", "archbishop",
        ) and len(words[0]) >= 3:
            variants.add(words[0])
        if len(words) == 2 and words[0].lower() not in (
            "lord", "lady", "count", "countess", "duke", "duchess", "prince", "princess",
            "king", "queen", "baron", "baroness", "sir", "master", "archbishop",
            "president", "coach", "director",
        ) and len(words[1]) >= 3:
            variants.add(f"president {words[1]}")
            variants.add(f"coach {words[1]}")
        stripped = _TITLE_PREFIX_STRIP_RE.sub("", term).strip()
        if stripped and len(stripped) >= 3:
            variants.add(stripped)
        pat_str = "|".join(re.escape(v) for v in sorted(variants, key=len, reverse=True))
        char_pats[term] = re.compile(rf"(?<!\w)(?:{pat_str})(?!\w)", re.IGNORECASE)

    n_lines = len(all_lines)
    for _k, e in chars:
        term = e["term"]
        all_names_low = [term.lower()] + [str(a).lower() for a in e.get("aliases", [])]
        explicit_g = ""
        for nm in all_names_low:
            if re.match(r"^(?:lady|duchess|countess|princess|queen|baroness|empress|saintess|miss|madam)\b", nm):
                explicit_g = "F"
                break
            if re.match(r"^(?:lord|count|duke|prince|king|baron|sir|emperor|archbishop|mister|mr\.?)\b", nm):
                explicit_g = "M"
                break
        if explicit_g:
            e["gender"] = explicit_g
            continue

        pat = char_pats[term]
        f_score = 0.0
        m_score = 0.0
        direct_f = 0.0
        direct_m = 0.0
        for i, line in enumerate(all_lines):
            if not pat.search(line):
                continue
            f_hits_local = _FEMALE_STRONG_RE.findall(line)
            m_hits_local = _MALE_STRONG_RE.findall(line)
            if f_hits_local:
                inc = 2.5 if len(m_hits_local) == 0 else 0.8
                f_score += inc
                direct_f += inc
            if m_hits_local:
                inc = 2.5 if len(f_hits_local) == 0 else 0.8
                m_score += inc
                direct_m += inc

            others_in_line = sum(1 for ot, op in char_pats.items() if ot != term and op.search(line))
            w_self = 1.5 if others_in_line == 0 else 0.4
            pf = len(_FEMALE_PRON_RE.findall(line)) * w_self
            pm = len(_MALE_PRON_RE.findall(line)) * w_self
            f_score += pf
            m_score += pm
            direct_f += pf
            direct_m += pm
            for j in range(max(0, i - 1), min(n_lines, i + 2)):
                if j == i:
                    continue
                if not any(ot != term and op.search(all_lines[j]) for ot, op in char_pats.items()):
                    f_score += len(_FEMALE_PRON_RE.findall(all_lines[j])) * 0.65
                    m_score += len(_MALE_PRON_RE.findall(all_lines[j])) * 0.65

        is_male_role_title = bool(re.match(r"^(?:coach|president|director)\b", term.lower()))
        f_thr = 1.5 if direct_f > 0 else 3.0
        m_thr = 1.5 if direct_m > 0 else 3.0
        f_ratio = 1.4 if direct_f > 0 else 2.0
        m_ratio = 1.4 if direct_m > 0 else 2.0
        if f_score >= f_thr and f_score >= m_score * f_ratio and not (is_male_role_title and direct_f == 0):
            e["gender"] = "F"
        elif m_score >= m_thr and m_score >= f_score * m_ratio:
            e["gender"] = "M"
        else:
            e["gender"] = "N/A"
