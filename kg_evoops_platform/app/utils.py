import csv
import io
import json
import re
import time
import uuid
from difflib import SequenceMatcher
from typing import Any, Dict, Iterable, List, Optional


def now() -> float:
    return time.time()


def uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def pretty(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def loads(text: str, default: Any = None) -> Any:
    if text is None:
        return default
    try:
        return json.loads(text)
    except Exception:
        return default


def normalize_name(s: str) -> str:
    s = str(s or "").strip()
    s = re.sub(r"\s+", "", s)
    return s.strip("，。；;：:、,.()（）[]【】<>《》\"'“”‘’")


def normalize_predicate(s: str) -> str:
    s = normalize_name(s)
    mapping = {
        "关联": "相关",
        "有关": "相关",
        "反应": "参与反应",
        "分解": "分解",
        "产生": "生成",
        "生成": "生成",
        "反应生成": "反应生成",
        "催化": "催化",
        "包括": "包含",
        "包含": "包含",
        "属于": "属于",
        "是": "属于",
        "用于": "用于",
        "检验": "检验",
        "检验方法": "检验方法",
        "盛放": "盛放",
        "存储": "盛放",
        "需要": "需要",
        "组成": "组成",
    }
    return mapping.get(s, s)


def sim(a: str, b: str) -> float:
    a, b = normalize_name(a).lower(), normalize_name(b).lower()
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return max(0.85, SequenceMatcher(None, a, b).ratio())
    return SequenceMatcher(None, a, b).ratio()


def split_sentences(text: str) -> List[str]:
    parts = re.split(r"[。！？!?；;\n\r]+", str(text or ""))
    return [p.strip() for p in parts if p.strip()]


def clean_phrase(text: str, max_len: int = 40) -> str:
    text = normalize_name(text)
    for p in ["其中", "同时", "然后", "因此", "所以", "实验中", "该", "此", "一种", "一个", "通过", "将", "把", "可", "可以", "能够", "会"]:
        if text.startswith(p) and len(text) > len(p) + 1:
            text = text[len(p):]
    text = text.strip("的地得了和与及在于对被把将")
    if len(text) > max_len:
        text = text[-max_len:]
    return text


def guess_type(name: str, context: str = "") -> str:
    t = f"{name}{context}"
    if any(k in t for k in ["试管", "烧杯", "酒精灯", "量筒", "漏斗", "木条", "导管", "仪器", "装置"]):
        return "实验仪器"
    if any(k in t for k in ["过氧化氢", "二氧化锰", "氧气", "氢气", "水", "二氧化碳", "溶液", "酸", "碱", "盐", "试剂", "药品"]):
        return "实验物质"
    if any(k in t for k in ["反应", "分解", "燃烧", "沉淀", "氧化", "还原", "过程"]):
        return "实验过程"
    if any(k in t for k in ["现象", "变色", "气泡", "沉淀", "复燃", "放热"]):
        return "实验现象"
    if any(k in t for k in ["催化剂", "条件", "温度", "浓度"]):
        return "实验条件"
    return "实验概念"


def read_csv_text(text: str) -> List[Dict[str, str]]:
    text = (text or "").lstrip("\ufeff")
    if not text.strip():
        return []
    try:
        dialect = csv.Sniffer().sniff(text[:4096])
    except Exception:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    if not reader.fieldnames:
        return []
    return [{str(k).strip(): (v or "").strip() for k, v in row.items()} for row in reader]


def first_col(row: Dict[str, str], candidates: List[str]) -> str:
    lower = {k.lower(): k for k in row.keys()}
    for c in candidates:
        if c.lower() in lower:
            return lower[c.lower()]
    return ""


def relation_key(s: str, p: str, o: str) -> str:
    return f"{normalize_name(s)}|{normalize_predicate(p)}|{normalize_name(o)}"


def dedupe(items: Iterable[Dict[str, Any]], keys: List[str]) -> List[Dict[str, Any]]:
    seen, out = set(), []
    for item in items:
        k = tuple(normalize_name(str(item.get(x, ""))) for x in keys)
        if k in seen:
            continue
        seen.add(k)
        out.append(item)
    return out
