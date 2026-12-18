#!/usr/bin/env python3
"""离线拓展「账单分类」规则表：语义泛化 + 置信度。

输入：
  .sheet-materials/20261215_204739/icost_records.json   iCost 导出账单（4803 条）
  web/src/bills/rules.json                             现有人工规则（作为高置信基线）
  ~/Downloads/支付宝交易明细*_分类整理.csv / _历史对齐版.csv  用户确认过的金标准

输出：
  web/src/bills/rules.json   带置信度的规则 [关键词, 分类, 置信度]（覆盖更新）
  bill_tools/train_report.json  训练与金标准评估报告

三层规则：
  1) 人工规则：用户逐条确认过，置信度 0.90 起（若新数据支持则按经验后验上调）。
  2) 挖掘规则：从备注词段统计 P(分类|词)，带平滑后验 × 支持度 × 词长特异性。
  3) 语义泛化：字符 bigram Jaccard 相似检索（轻量小模型），把与已知规则词
     高度相似的未见词扩展为别名规则，置信度按相似度打折。
所有置信度落在 (0,1)，前端多命中时直接取最高，无需运行时 iCost 账单。
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / ".sheet-materials/20261215_204739/icost_records.json"
RULES = ROOT / "web/src/bills/rules.json"
REPORT = ROOT / "bill_tools/train_report.json"
GOLD = [
    "/Users/searra/Downloads/支付宝交易明细(20261011-20261029)_分类整理.csv",
    "/Users/searra/Downloads/支付宝交易明细(20261119-20261203)_分类改写_历史对齐版.csv",
]

MIN_SUPPORT = 2          # 挖掘规则最少出现记录数
MIN_PURITY = 0.80        # 词归入单一分类的最低占比
SIM_THRESHOLD = 0.62     # 语义泛化的字符 overlap 阈值
SIM_DISCOUNT = 0.72      # 泛化规则置信度折扣
MANUAL_FLOOR = 0.95      # 人工确认规则的置信度下限（高于任何统计挖掘规则）
HOLDOUT = 0.2

STOP = set("""
订单 平台商户 商户全称 支付方式 付款 收款 消费 扫二维码付款 扫一扫 二维码 收钱码
收款方备注 转账备注 发给 转给 来自 等多件 优惠价 活动价 狂欢价 实际支付 已支付
先用后付 先乘后付 自动攒 小荷包 订单号 交易号 流水号 编号 购买 充值 退款
美团订单 大众点评订单 小红书订单 美团平台商户 拼多多平台商户 外卖订单 超市消费
中国 有限公司 投资有限公司 科技 服务有限公司 店 商城 旗舰店 官方
""".split())
SEG = re.compile(r"[\s＞>;；\-–—•·（）()【】\[\]/／,，。:：+｜|]+")


def categories_from_frontend() -> set[str]:
    src = (ROOT / "web/src/bills/classify.ts").read_text(encoding="utf-8")
    m = re.search(r"export const categories = \((.*?)\)\.split\(' '\)", src, re.S)
    if not m:
        raise RuntimeError("无法从 classify.ts 解析 categories")
    return set("".join(re.findall(r"'([^']*)'", m.group(1))).split())


def norm(s: str) -> str:
    return re.sub(r"[\s\W_]+", "", s.lower(), flags=re.UNICODE)


def clean(s: str) -> str:
    return norm(re.sub(r"\d{6,}", "", s.lower()))


def segments(s: str) -> list[str]:
    out = []
    for seg in SEG.split(s):
        seg = seg.strip()
        if not (2 <= len(seg) <= 12) or seg in STOP or re.fullmatch(r"[\d.]+", seg):
            continue
        if not re.search(r"[\u4e00-\u9fffA-Za-z]", seg):
            continue
        if re.match(r"^(订单|编号|交易|流水|尾号|支付方式|合计|共计)", seg):
            continue
        out.append(seg.lower())
    return out


def sig(s: str) -> set[str]:
    """单字 + bigram 签名：对中文短词的语义泛化比纯 bigram Jaccard 更稳。"""
    t = norm(s)
    return set(t) | {t[i:i + 2] for i in range(len(t) - 1)}


def overlap(a: set[str], b: set[str]) -> float:
    return len(a & b) / min(len(a), len(b)) if a and b else 0


def confidence(top_n: int, total: int, kw: str) -> float:
    """平滑后验 × 支持度 × 词长特异性，让置信度同时表达「可靠」和「具体」。"""
    post = (top_n + 0.5) / (total + 1)
    support = 0.85 + 0.15 * min(1.0, math.log1p(total) / 5)
    spec = 0.80 + 0.20 * min(1.0, len(kw) / 6)
    return round(min(post * support * spec, 0.999), 4)


def load_gold() -> list[dict]:
    out = []
    for p in GOLD:
        path = Path(p)
        if not path.exists():
            continue
        lines = path.read_bytes().decode("gb18030").splitlines()
        hi = next((i for i, l in enumerate(lines) if l.startswith("交易时间,")), None)
        if hi is None:
            continue
        for l in lines[hi + 1:]:
            c = l.split(",")
            if not re.match(r"^\d{4}[-/]", c[0]):
                continue
            out.append({"truth": c[1].strip(), "text": norm(c[2] + " " + (c[4] if len(c) > 4 else "")),
                        "merchant": c[2], "product": c[4] if len(c) > 4 else ""})
    return out


def gold_eval(rules: list[list], gold: list[dict]) -> dict:
    labeled = [g for g in gold if g["truth"]]
    blank = [g for g in gold if not g["truth"]]
    hit = correct = wrong = new_write = blank_ok = 0
    details = []
    for g in gold:
        hits = [(r[2], r[1], r[0]) for r in rules if r[0] in g["text"]]
        conf, pred, kw = max(hits, key=lambda x: x[0]) if hits else (0, "", "")
        if g["truth"]:
            if pred:
                hit += 1
                if pred == g["truth"]:
                    correct += 1
                else:
                    wrong += 1
                    details.append({"kw": kw, "pred": pred, "truth": g["truth"], "text": g["text"][:50]})
        else:
            if pred:
                new_write += 1
                details.append({"kw": kw, "pred": pred, "truth": "(原留空)", "text": g["text"][:50]})
            else:
                blank_ok += 1
    return {"goldTotal": len(gold), "labeled": len(labeled), "blank": len(blank),
            "hit": hit, "hitRate": round(hit / len(labeled), 4),
            "accuracy": round(correct / hit, 4) if hit else 0, "wrong": wrong,
            "newWriteOnBlank": new_write, "blankKept": blank_ok, "details": details}


def main() -> None:
    cats = categories_from_frontend()
    recs = json.loads(DATA.read_text(encoding="utf-8"))
    data = []
    for r in recs:
        if r["类型"] != "支出" or not r["备注"].strip():
            continue
        child, parent = r["二级分类"].strip(), r["一级分类"].strip()
        lab = child if child in cats else parent
        if lab not in cats:
            continue
        text = clean(r["备注"])
        if len(text) >= 2:
            data.append({"date": r["日期"], "text": text, "raw": r["备注"], "label": lab})
    data.sort(key=lambda d: d["date"])
    cut = int(len(data) * (1 - HOLDOUT))
    train = data[:cut]
    print(f"训练样本 {len(data)}（时间留出 {len(data) - cut}），标签 {len(set(d['label'] for d in data))} 个")

    manual = [(r[0], r[1]) for r in json.loads(RULES.read_text(encoding="utf-8"))]
    manual_map = dict(manual)
    counts: dict[str, Counter] = defaultdict(Counter)
    vocab: set[str] = set()
    for d in train:
        segs = set(segments(d["raw"]))
        vocab |= segs
        for seg in segs:
            counts[seg][d["label"]] += 1
    print(f"备注词段词表 {len(vocab)} 个，其中 {len(counts)} 个有标签分布")

    rules: dict[str, tuple[str, float, str]] = {}
    for kw, cat in manual:
        c = counts.get(kw)
        total = sum(c.values()) if c else 0
        conf = confidence(c[cat], total, kw) if c and c.most_common(1)[0][0] == cat else MANUAL_FLOOR
        rules[kw] = (cat, round(max(conf, MANUAL_FLOOR), 4), "人工")
    mined = 0
    for kw, c in counts.items():
        total = sum(c.values())
        lab, n = c.most_common(1)[0]
        if total < MIN_SUPPORT or n / total < MIN_PURITY or kw in rules:
            continue
        if kw in manual_map and manual_map[kw] != lab:
            continue
        rules[kw] = (lab, min(confidence(n, total, kw), MANUAL_FLOOR - 0.01), "挖掘")
        mined += 1

    # 语义泛化：把与已知规则词字符形状高度相似的未见词扩展为别名规则
    seeds = {k: sig(k) for k in rules}
    generalized = 0
    for word in vocab - set(rules):
        c = counts.get(word)
        if not c:
            continue
        total = sum(c.values())
        lab, n = c.most_common(1)[0]
        if total < MIN_SUPPORT or n / total < MIN_PURITY:
            continue
        wg = sig(word)
        best_sim, best_kw = 0.0, ""
        for seed, sg in seeds.items():
            if abs(len(seed) - len(word)) > 3 or len(wg & sg) < 3:
                continue
            sim = overlap(wg, sg)
            if sim > best_sim:
                best_sim, best_kw = sim, seed
        if best_sim >= SIM_THRESHOLD and rules[best_kw][0] == lab:
            rules[word] = (lab, round(confidence(n, total, word) * best_sim * SIM_DISCOUNT, 4), "泛化")
            generalized += 1

    # 去掉被更长同分类规则包含且置信度更低的冗余词
    keys = sorted(rules, key=lambda k: -len(k))
    redundant = set()
    for kw in keys:
        for long in keys:
            if len(long) <= len(kw):
                break
            if kw in long and rules[long][0] == rules[kw][0] and rules[long][1] >= rules[kw][1]:
                redundant.add(kw)
                break
    for kw in redundant:
        rules.pop(kw, None)

    out = [[kw, v[0], v[1]] for kw, v in rules.items()]
    out.sort(key=lambda r: (-r[2], -len(r[0]), r[0]))
    payload = json.dumps(out, ensure_ascii=False, indent=1) + "\n"
    RULES.write_text(payload, encoding="utf-8")
    (ROOT / "server/bill_rules.json").write_text(payload, encoding="utf-8")  # 服务端规则同源
    sources = Counter(rules[k][2] for k in rules)
    print(f"规则 {len(out)} 条：{dict(sources)}（去冗余 {len(redundant)}）")

    gold = load_gold()
    report = {"train": len(data), "labels": len(set(d['label'] for d in data)),
              "manual": len(manual), "mined": mined, "generalized": generalized,
              "redundant": len(redundant), "rules": len(out), "sources": dict(sources),
              "simThreshold": SIM_THRESHOLD, "simDiscount": SIM_DISCOUNT}
    report["goldAll"] = gold_eval(out, gold)
    report["goldExact"] = gold_eval([[kw, v[0], v[1]] for kw, v in rules.items() if v[2] != "泛化"], gold)
    only_manual = [[kw, cat, 0.9] for kw, cat in manual]
    report["baselineManual"] = gold_eval(only_manual, gold)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n金标准（用户确认过的 %d 笔，其中 %d 笔有分类）：" % (report['goldAll']['goldTotal'], report['goldAll']['labeled']))
    for k in ("baselineManual", "goldExact", "goldAll"):
        e = report[k]
        print(f"  {k}: 命中 {e['hit']}/{e['labeled']} ({e['hitRate']:.1%})  准确率 {e['accuracy']:.1%}  误判 {e['wrong']}  原本留空被新写入 {e['newWriteOnBlank']}")
    print("  误判/新增写入明细（前 12）：")
    for d in report["goldAll"]["details"][:12]:
        print(f"    {d['kw']} → {d['pred']}（应为 {d['truth']}）| {d['text']}")


if __name__ == "__main__":
    main()
