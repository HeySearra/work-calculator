"""账单分类的服务端推理层。

- 模型与规则都是离线训练好的静态 JSON，运行时零 ML 依赖（服务器只有 fastapi）。
- 决策：高置信规则自动写入；规则未命中时小模型只给 top-3 候选，不自动写分类。
  依据是金标准实测：模型自动写入准确率仅约 50%，而 top-3 能召回 39% 的正确标签。
- 上传文件只在临时目录短暂存在，请求结束立即删除；另有 TTL 清理兜底。
"""
from __future__ import annotations

import io
import json
import math
import re
import shutil
import tempfile
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

_HERE = Path(__file__).parent
MODEL = json.loads((_HERE / "bill_model.json").read_text(encoding="utf-8"))
RULES = json.loads((_HERE / "bill_rules.json").read_text(encoding="utf-8"))

# gram → [(分类, 权重)] 倒排，推理复杂度只与文本长度有关
_POST: dict[str, list] = {}
for _lab, _vec in MODEL["weights"].items():
    for _g, _w in _vec:
        _POST.setdefault(_g, []).append((_lab, _w))
_BIAS = MODEL["bias"]
_IDF = MODEL["idf"]
_T = MODEL["temperature"]

TMP_BASE = Path(tempfile.gettempdir()) / "workcalc-bills"
TMP_TTL = 600            # 残留目录最长保留 10 分钟
MAX_UPLOAD = 20 * 1024 * 1024
RULE_AUTO = 0.90         # 规则自动写入的置信度门槛（人工确认规则 >=0.95）


def norm(s: str) -> str:
    return re.sub(r"[\s\W_]+", "", s.lower(), flags=re.UNICODE)


def feats(s: str) -> set[str]:
    return {s[i:i + n] for n in (2, 3) for i in range(len(s) - n + 1)}


def cleanup() -> int:
    """定时/兜底清理：删掉超过 TTL 的残留临时目录。不触碰其它文件。"""
    if not TMP_BASE.is_dir():
        return 0
    now, n = time.time(), 0
    for d in TMP_BASE.iterdir():
        if d.is_dir() and now - d.stat().st_mtime > TMP_TTL:
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    return n


def temp_dir() -> str:
    TMP_BASE.mkdir(parents=True, exist_ok=True)
    cleanup()
    return tempfile.mkdtemp(dir=TMP_BASE)


def model_topk(text: str, k: int = 3) -> tuple[list[tuple[str, float]], float]:
    scores = _BIAS.copy()
    for g in feats(text):
        v = _IDF.get(g)
        if v:
            for lab, w in _POST.get(g, ()):
                scores[lab] += w * v
    order = sorted(scores.items(), key=lambda x: -x[1])
    mx = order[0][1]
    ex = [(lab, math.exp((v - mx) / _T)) for lab, v in order]
    z = sum(e for _, e in ex)
    probs = [(lab, e / z) for lab, e in ex]
    return probs[:k], probs[0][1] - (probs[1][1] if len(probs) > 1 else 0)


def decide(text: str, old: str = "") -> dict:
    """返回单笔决策：分类、置信度、依据、是否待核对、top-3 候选。"""
    hits = [(kw, cat, conf) for kw, cat, conf in RULES if kw in text]
    top = max(hits, key=lambda x: (x[2], len(x[0]))) if hits else None
    cand, margin = model_topk(text)
    candidates = [{"cat": c, "p": round(p, 4)} for c, p in cand]
    if top and top[2] >= RULE_AUTO:
        return {"cat": top[1], "conf": top[2],
                "reason": f"规则「{top[0]}」置信度 {top[2]:.2f}" + (f"（{len(hits)} 条命中）" if len(hits) > 1 else ""),
                "review": False, "margin": round(margin, 4), "candidates": candidates}
    # 小模型只作候选提示：自动写入实测误判率高，交给用户在下拉里选
    hint = "，".join(f"{c['cat']} {c['p']:.0%}" for c in candidates[:3])
    if old == "餐饮美食":
        return {"cat": "餐饮", "conf": 0.60, "reason": "餐饮美食兜底｜可改为：" + hint,
                "review": True, "margin": round(margin, 4), "candidates": candidates}
    return {"cat": "", "conf": 0.0, "reason": f"需确认｜模型候选：{hint}",
            "review": True, "margin": round(margin, 4), "candidates": candidates}


# ---------- 上传账单解析（只读文本，不改字节） ----------

def parse_alipay(data: bytes) -> list[dict]:
    try:
        text = data.decode("gb18030")
    except UnicodeDecodeError:
        text = data.decode("utf-8")
    lines = text.splitlines()
    hi = next((i for i, l in enumerate(lines) if l.startswith("交易时间,交易分类,交易对方")), None)
    if hi is None:
        raise ValueError("未找到支付宝原始表头")
    out = []
    for n, line in enumerate(lines[hi + 1:], start=hi + 2):
        c = line.split(",")
        if not re.match(r"^\d{4}[-/]", c[0]):
            continue
        merchant = c[2] if len(c) > 2 else ""
        product = c[4] if len(c) > 4 else ""
        out.append({"n": n, "time": c[0], "old": c[1], "merchant": merchant,
                    "product": product, "dir": c[5] if len(c) > 5 else "",
                    "amount": c[6] if len(c) > 6 else "",
                    "status": c[8] if len(c) > 8 else "", "text": norm(merchant + " " + product)})
    return out


_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def parse_wechat(data: bytes) -> list[dict]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            strings = ["".join(t.text or "" for t in si.iter(_NS + "t")) for si in root.findall(_NS + "si")]
        root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        rows = []
        for r in root.iter(_NS + "row"):
            cells = {}
            for c in r.findall(_NS + "c"):
                ref = c.get("r", "")
                if not ref or not re.match(r"^[A-U]\d+$", ref):
                    continue
                col = ord(ref[0]) - 65
                if c.get("t") == "s":
                    v = strings[int(c.findtext(_NS + "v") or 0)]
                elif c.get("t") == "inlineStr":
                    v = "".join(t.text or "" for t in c.iter(_NS + "t"))
                else:
                    v = c.findtext(_NS + "v") or ""
                cells[col] = v
            rows.append({"n": int(r.get("r", 0)), "cells": cells})
    out = []
    for row in rows:
        c = row["cells"]
        time_ = str(c.get(0, ""))
        if not re.match(r"^\d{4}[-/]", time_):
            continue
        merchant, product = str(c.get(2, "")), str(c.get(3, ""))
        out.append({"n": row["n"], "time": time_, "old": str(c.get(1, "")), "merchant": merchant,
                    "product": product, "dir": str(c.get(4, "")), "amount": str(c.get(5, "")),
                    "status": "", "text": norm(merchant + " " + product)})
    return out


def analyze(data: bytes, platform: str) -> dict:
    if len(data) > MAX_UPLOAD:
        raise ValueError("账单文件超过 20 MB")
    rows = parse_alipay(data) if platform == "支付宝" else parse_wechat(data)
    if not rows:
        raise ValueError("账单中未找到交易")
    items = []
    for r in rows:
        d = decide(r["text"], r["old"])
        items.append({**r, **d})
        items[-1].pop("text", None)  # 不把归一化文本返回给前端，减少明文回传
    return {"platform": platform, "mode": "server-model", "items": items}
