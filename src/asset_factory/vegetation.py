"""植被／開放曲面判斷（詞級，非子字串）。

v26 第一次大考：木桶「riveted brass and **oak** … oil drum」與桌子「sturdy **oak** drafting table」被當成植被，
概念圖被加上「樹冠團塊、粗樹幹」→ 生成出盆栽 → VLM 連續退件、兩次 OOM、世界缺木桶而中止。
舊版還是子字串比對：elm⊂helmet、oak⊂cloak、tree⊂street、pine⊂spine 都會誤判。

規則（asset_id 與 prompt 合併成詞，整詞比對）：
- 必須出現「本身就是植物」的名詞（tree／bush／hedge／fern／bamboo…）才算植被。
- 單獨的樹種字（oak、pine、maple…）多半是木材材質（oak cask、pine crate），不算；
  canopy／foliage／vine 也不單獨觸發（「silk canopy」遮棚、「vine-wrapped tower」）。
- 開放曲面另外接受南瓜造型與真正的珊瑚礁造型（「coral reef／staghorn」），不看 coral_ 主題前綴。
"""
from __future__ import annotations

import re

# 只有這些「本身就是植物」的名詞才算；canopy／foliage 不單獨觸發（「silk canopy」遮棚攤位），樹種字一律不單獨觸發
TREE_NOUNS: frozenset[str] = frozenset({
    "tree", "trees", "sapling", "saplings", "topiary", "bush", "bushes", "shrub", "shrubs", "hedge", "hedges",
    "fern", "ferns", "bamboo",
})
PLANT_NOUNS: frozenset[str] = TREE_NOUNS | frozenset({
    "cactus", "cacti", "saguaro", "grass", "seaweed", "kelp", "mushroom", "mushrooms",
})
SPECIES: frozenset[str] = frozenset({
    "willow", "maple", "elm", "birch", "pine", "oak", "cottonwood", "palm", "cypress", "cedar", "spruce",
    "sakura", "baobab", "acacia", "banyan", "redwood", "sequoia", "ash", "yew", "juniper",
})
# 開放曲面（多殼、非水密）額外允許：南瓜類有機造型（女巫主題）、真正的珊瑚礁造型（不是 coral_ 主題前綴）
OPEN_SURFACE_EXTRA: frozenset[str] = frozenset({"pumpkin", "pumpkins"})
CORAL_FORMS = re.compile(r"\bcoral (reef|cluster|formation|branch|branches|fan|fans)\b|\bstaghorn\b|\breef cluster\b")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z]+", (text or "").lower().replace("_", " "))


def is_vegetation(asset_id: str, prompt: str = "", *, trees_only: bool = False) -> bool:
    nouns = TREE_NOUNS if trees_only else PLANT_NOUNS
    words = set(_words(asset_id)) | set(_words(prompt))
    return bool(words & nouns)


def allow_open_surface(asset_id: str, prompt: str = "", asset_type: str = "") -> bool:
    if is_vegetation(asset_id, prompt):
        return True
    text = " ".join(_words(f"{prompt} {asset_type}"))
    words = set(_words(f"{asset_id} {prompt} {asset_type}"))
    return bool(words & OPEN_SURFACE_EXTRA) or bool(CORAL_FORMS.search(text))


# 岩石／晶石類（上採樣 OOM 預判範圍之一）：只收「本身就是岩塊」的名詞；stone／obsidian／marble 多半是材質
# （stone arch、obsidian chest），不單獨觸發。
ROCK_NOUNS: frozenset[str] = frozenset({
    "rock", "rocks", "boulder", "boulders", "crystal", "crystals", "geode", "geodes", "ore", "slag", "basalt",
    "stalagmite", "stalagmites", "stalactite", "stalactites", "monolith", "menhir", "outcrop",
})


def is_rock_like(asset_id: str, prompt: str = "") -> bool:
    words = set(_words(asset_id)) | set(_words(prompt))
    return bool(words & ROCK_NOUNS)
