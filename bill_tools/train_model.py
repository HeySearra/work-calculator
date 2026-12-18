#!/usr/bin/env python3
"""训练「账单分类」小模型，导出可在服务端零依赖推理的稀疏 JSON 权重。

模型：字符 2/3-gram TF-IDF + 加性对数几率（多项朴素贝叶斯判别式近似）
  score[c] = bias[c] + Σ_g tfidf(g) * w[c,g]   → softmax(score/T)

为什么选它：
  - 服务器只有 fastapi/uvicorn、2 核 1.6GB；纯 Python 字典求和即可推理，
    不需要 numpy/scikit-learn，也没有 pickle 跨 Python 版本兼容问题。
  - 天然输出概率与 top-k，能处理 iCost 标签噪声和「一笔可归两类」的歧义：
    概率接近时给候选让人选，而不是硬猜。
  - 稀疏导出（每类 top-K 权重），模型文件只有几百 KB。

噪声处理：
  - 同一备注对应多个分类时按频次拆成软标签，并降低该样本权重；
  - 标签平滑 + 温度校准，避免过自信；
  - 输出 top-3 与 margin，低置信一律留空待核对。
"""
from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bill_tools"))
from train_rules import DATA, RULES, categories_from_frontend, clean, norm, load_gold  # noqa: E402

OUT = ROOT / "server/bill_model.json"
REPORT = ROOT / "bill_tools/model_report.json"
TOP_GRAMS = 320          # 每类保留的判别性权重数
MIN_DF = 3               # n-gram 最少文档频次
MAX_FEATURES = 6000
ALPHA = 0.6              # 平滑
SOFT_WEIGHT = 0.6        # 歧义样本权重


def feats(s: str) -> set[str]:
    return {s[i:i + n] for n in (2, 3) for i in range(len(s) - n + 1)}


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
        t = clean(r["备注"])
        if len(t) >= 2:
            data.append({"date": r["日期"], "text": t, "label": lab})
    data.sort(key=lambda d: d["date"])
    cut = int(len(data) * 0.8)
    train, hold = data[:cut], data[cut:]

    # 软标签：同一备注多分类时按频次分布拆开，歧义样本降权
    groups: dict[str, list] = defaultdict(list)
    for d in train:
        groups[d["text"]].append(d["label"])
    label_of = {}
    for text, labs in groups.items():
        c = Counter(labs)
        label_of[text] = {l: SOFT_WEIGHT * n / len(labs) if len(c) > 1 else 1.0 for l, n in c.items()}

    df = Counter()
    for text in groups:
        df.update(feats(text))
    grams = [g for g, n in df.most_common(MAX_FEATURES) if n >= MIN_DF]
    gi = {g: i for i, g in enumerate(grams)}
    V = len(grams)
    idf = np.array([math.log(1 + len(groups) / (1 + df[g])) for g in grams], dtype=np.float32)
    labels = sorted({d["label"] for d in data})
    li = {l: i for i, l in enumerate(labels)}
    C = len(labels)
    print(f"训练 {len(groups)} 条去重文本 / 留出 {len(hold)}，类别 {C}，特征 {V}")

    # 累加类-特征 TF-IDF 质量（软标签加权）
    mass = np.zeros((C, V), dtype=np.float64)
    prior = np.zeros(C, dtype=np.float64)
    for text, dist in label_of.items():
        fs = feats(text)
        idx = [gi[g] for g in fs if g in gi]
        if not idx:
            continue
        x = idf[idx]
        for lab, w in dist.items():
            mass[li[lab], idx] += x * w
            prior[li[lab]] += w

    # 对数几率：log P(g|c) 减去各类均值，得到判别性权重
    logp = np.log((mass + ALPHA) / (mass.sum(axis=1, keepdims=True) + ALPHA * V))
    w = logp - logp.mean(axis=0, keepdims=True)
    bias = np.log((prior + 1) / (prior.sum() + C))

    # 稀疏导出：每类取 top-K 判别性权重（含少量负载作抑制项）
    sparse = {}
    for c, lab in enumerate(labels):
        order = np.argsort(-w[c])[:TOP_GRAMS]
        keep = [(grams[int(j)], round(float(w[c, j]), 4)) for j in order if w[c, j] > 0]
        sparse[lab] = keep
    model = {"type": "char-ngram-logodds", "n": (2, 3), "labels": labels,
             "weights": sparse, "idf": {g: round(float(v), 4) for g, v in zip(grams, idf)},
             "bias": {l: round(float(bias[i]), 4) for i, l in enumerate(labels)},
             "temperature": 1.0, "alpha": ALPHA, "softWeight": SOFT_WEIGHT}

    # gram → 类别倒排：推理只遍历文本里出现的 gram，不遍历全部类别权重
    postings: dict[str, list] = defaultdict(list)
    for lab, vec in sparse.items():
        for g, ww in vec:
            postings[g].append((lab, ww))
    idf_map = model["idf"]
    bias_map = model["bias"]

    def score_vec(text: str):
        s = bias_map.copy()
        for g in feats(text):
            v = idf_map.get(g)
            if v is None:
                continue
            for lab, ww in postings.get(g, ()):
                s[lab] += ww * v
        return s

    def predict(text: str, topk=3, raw=None):
        s = raw if raw is not None else score_vec(text)
        order = sorted(s.items(), key=lambda x: -x[1])
        mx = order[0][1]
        ex = [(lab, math.exp((v - mx) / model["temperature"])) for lab, v in order]
        z = sum(e for _, e in ex)
        probs = [(lab, e / z) for lab, e in ex]
        return probs[:topk], probs[0][1] - (probs[1][1] if len(probs) > 1 else 0)

    hold_raw = [score_vec(d["text"]) for d in hold]
    best_t, best_err = 1.0, 9e9
    for t in (0.3, 0.5, 0.8, 1.0, 1.5, 2.0, 3.0):
        model["temperature"] = t
        err = 0.0
        for d, raw in zip(hold, hold_raw):
            p, _ = predict(d["text"], raw=raw)
            err += abs((1 if p[0][0] == d["label"] else 0) - p[0][1])
        if err / len(hold) < best_err:
            best_t, best_err = t, err / len(hold)
    model["temperature"] = best_t

    hold_preds = [(d["label"], predict(d["text"], raw=raw)[0]) for d, raw in zip(hold, hold_raw)]
    top1 = sum(1 for truth, p in hold_preds if p[0][0] == truth) / len(hold_preds)
    top3 = sum(1 for truth, p in hold_preds if truth in [l for l, _ in p]) / len(hold_preds)
    print(f"iCost 留出集 top1 {top1:.1%} / top3 {top3:.1%}，温度 {best_t}")

    # 金标准账单：规则基线 vs 模型 vs 融合
    rules = json.loads(RULES.read_text(encoding="utf-8"))
    gold = load_gold()
    labeled = [g for g in gold if g["truth"]]
    res = {}
    for name in ("rules", "model", "fusion"):
        hit = cor = 0
        for g in gold:
            hits = [(r[2], r[1]) for r in rules if r[0] in g["text"]]
            rc, rlab = max(hits, key=lambda x: x[0]) if hits else (0, "")
            probs, margin = predict(g["text"])
            plab, pp = probs[0]
            pred = ""
            if name == "rules":
                pred = rlab
            elif name == "model":
                pred = plab if pp >= 0.55 and margin >= 0.25 else ""
            else:
                pred = rlab if rc >= 0.90 else (plab if pp >= 0.55 and margin >= 0.25 else (rlab if rc >= 0.70 else ""))
            if g["truth"] and pred:
                hit += 1
                cor += (pred == g["truth"])
        res[name] = {"hit": hit, "of": len(labeled), "accuracy": round(cor / hit, 4) if hit else 0}
        print(f"  金标准 {name}: 命中 {hit}/{len(labeled)}，准确率 {res[name]['accuracy']:.1%}")

    OUT.write_text(json.dumps(model, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    report = {"train": len(groups), "holdout": len(hold), "classes": C, "features": V,
              "topGrams": TOP_GRAMS, "temperature": best_t, "iCostTop1": round(top1, 4),
              "iCostTop3": round(top3, 4), "gold": res,
              "sizeKB": round(OUT.stat().st_size / 1024, 1)}
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"模型已导出 {OUT} ({report['sizeKB']} KB)")


if __name__ == "__main__":
    main()
