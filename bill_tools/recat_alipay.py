#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""支付宝账单「交易分类」改写工具。

把支付宝导出的 CSV 里「交易分类」列改写成 iCost 认可的分类名，
导出后可直接导入 iCost。表头与其余所有字节保持不变。

设计要点（来自 2026-12-11/13 的实测）：
1. iCost 导入时拿分类列的值去自己的分类树找同名：命中二级名显示「一级-二级」，
   撞上孤立脏一级名会原样显示（如「餐饮美食」），找不到显示红点未分类。
   => 绝不保留支付宝原分类值，只用它查一次兜底表。
   少数一级分类（日用百货 / 运动 / 服饰 / 宠物）历史里存在「二级为空」的记录，
   这几类按用户指定写一级名，属于例外，需 iCost 导入验证是否识别。
2. 决策五层优先级，命中即停止：
   历史账单记忆 > 语义覆盖词 > 关键词规则 > 支付宝原分类兜底 > 留空
   语义覆盖词的优先级高于普通关键词（不受「长词优先」影响），但低于历史记忆，
   用于「商品名里带某个类别词就必须归该类」的场景，例如「宠物」要压过「收纳」。
3. 支付宝 CSV：GB18030、前若干行说明 CRLF + 数据行 LF-only、13 列（末尾多逗号）、
   订单号带 Tab。用 splitlines(keepends=True) 保留原始换行，只改第 2 个字段。
4. 默认剔除基金定投 / 保险 / 余额宝资金流转（「不记」口径）。

用法示例：
  python3 recat_alipay.py
  python3 recat_alipay.py --input 账单.csv --output 整理后.csv --history iCost.xlsx
  python3 recat_alipay.py --keep-original        # 未命中时保留原值（仅用于对照实验）
  python3 recat_alipay.py --keep-excluded       # 不剔除理财保险
  python3 recat_alipay.py --report report.json  # 导出逐笔决策明细

依赖：标准库；--rules / --history 用到 openpyxl（pip install openpyxl）。
"""

from __future__ import annotations

import argparse
import collections
import csv
import io
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ENC = "gb18030"
HEADER_PREFIX = "交易时间,"
CAT_IDX = 1                  # 「交易分类」是第 2 列
N_FIELDS = 13               # 支付宝导出末尾多一个逗号，所以是 13 段
SIM_THRESHOLD = 0.85        # 历史备注相似度阈值

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DEFAULT_INPUT = Path.home() / "Downloads" / "支付宝交易明细(20261119-20261203).csv"
DEFAULT_RULES = ROOT / "账单分类规则表.xlsx"
DEFAULT_HISTORY = Path.home() / "Downloads" / "（仅供查看，不用于数据恢复）iCost_20261211161232.xlsx"

# ---------------------------------------------------------------- 不记账口径
# 原分类命中即剔除
EXCLUDE_CATEGORIES = {"投资理财", "保险"}
# 商品说明 / 交易对方 命中即剔除（基金买入退款的原分类是「退款」，靠这条兜住）
EXCLUDE_KEYWORDS = ("蚂蚁财富", "余额宝", "基金买入", "基金卖出", "定投计划")

# ------------------------------------------------------- 兜底：支付宝原分类 → 二级分类
# 只在历史记忆和关键词规则都没命中时使用；值用完即弃，不写回分类列。
# 服饰类泛化目标：用户 2026-12-13 指定写「服饰」（iCost 一级分类，下有 衣服112/饰品15/鞋7）。
# 历史里服饰消费绝大多数归二级「衣服」，直接写「服饰」的记录为 0，故这是「写一级名」的第三个例外
# （前两个是 日用百货、运动）。若 iCost 导入后不认一级名，把这里改成 "衣服" 即可整体切换。
APPAREL_TARGET = "服饰"

FALLBACK: dict[str, str] = {
    "餐饮美食": "三餐",
    # 刻意不加「服饰装扮→服饰」兜底：支付宝原分类不准，会把「裤架收纳盒」这类
    # 家居用品也判成服饰（针对性测试已复现）。服饰泛化只走上面的关键词规则，
    # 未命中的保守留空，比粗放兜底更准；需要更彻底时再补具体品类词。
    # 「日用百货」恰是她 iCost 里真实的一级分类（历史 154 条，二级全部为空），
    # 与支付宝原分类同名。这里不是「保留原值」，而是查映射表后主动写入她认可的名字。
    # 历史记忆层只索引带二级分类的备注，二级为空的记录召回不到，故靠这层兜底。
    # 例：小林百货(九眼桥店) 历史里是 日用百货-，账单里原分类也是日用百货。
    "日用百货": "日用百货",
    # 按需补充，例如："服饰装扮": "衣服",
}

# 兜底例外词：支付宝「餐饮美食」里混着零食/饮料/水果，一律填「三餐」会判错。
# 2026-12-13 验证集实测：盒马「云南风味米布」真实分类是「零食」，被兜底误判成「三餐」。
# 命中例外词时跳过兜底、保守留空（不猜细分分类），由人工复核或后续细规则处理。
FALLBACK_EXCEPT: dict[str, tuple[str, ...]] = {
    "餐饮美食": ("米布", "糕点", "蛋糕", "面包", "零食", "饮料", "奶茶",
                 "咖啡", "水果", "冰淇淋", "酒水"),
}

# ------------------------------------------------------------- 本轮调试新增的规则
# 说明：单字「猫」噪声大（116 条含猫记录里 27 条是「天猫 / 猫人 / 熊猫 / 招财猫」），
# 因此只用猫用品词；目标按用户确认写「暮暮年年」（宠物一级下的二级）。
# 「羽绒服 / 保暖外套」用于补齐鸭鸭羽绒服及对应退款；历史里归「服饰-衣服」。
EXTRA_RULES: list[tuple[str, str]] = [
    ("猫罐头", "暮暮年年"),
    ("猫条", "暮暮年年"),
    ("猫粮", "暮暮年年"),
    ("猫砂", "暮暮年年"),
    ("猫窝", "暮暮年年"),
    ("猫抓板", "暮暮年年"),
    ("猫爬架", "暮暮年年"),
    ("猫零食", "暮暮年年"),
    ("羽绒服", "衣服"),
    ("保暖外套", "衣服"),
    # 2026-12-13 用户最终指定：户外头灯归「运动」。
    # 理由：骑行 / 徒步 / 露营等场景都能用，不宜归到任一具体二级分类。
    # 「运动」是她 iCost 的一级分类（下有骑行/露营/攀岩/健身等 7 个二级），
    # 历史里这条就是 运动-（二级空），与「日用百货」同属「写一级名」的例外。
    # 头灯/照明灯在历史里各只出现这 1 条，加规则不会误伤其他记录。
    ("头灯", "运动"),
    ("照明灯", "运动"),
    # 用户追加：帐篷、登山杖等跨场景户外装备同样归一级「运动」。
    # 这几个词在 iCost 历史账单里出现次数为 0，故不会覆盖任何历史习惯；
    # 明确不加：天幕(含娱乐-电影&演出)、折叠椅(日用百货)、露营/徒步/登山/背包/户外(跨多类)。
    ("帐篷", "运动"),
    ("登山杖", "运动"),
    ("睡袋", "运动"),
    ("防潮垫", "运动"),
    ("登山包", "运动"),
    # 2026-12-13 从 iCost 历史账单挖的高置信词（均有多条一致记录支撑）
    ("攀岩", "攀岩"),              # 8 条中 7 条 运动-攀岩
    ("跑鞋", "鞋"),                # 2/2 服饰-鞋（覆盖「越野跑鞋」）
    ("伊曲康唑", "门诊/买药"),      # 4/4 医疗-门诊/买药
    ("鞋柜", "家电家具"),          # 3 条中 2 条 住房-家电家具
    # 2026-12-13 用户要求「泛化」：袜子、外套、裤子、裙子等服饰类词统一归 APPAREL_TARGET。
    # 用户明确举例的 4 个词 + 历史上高度一致的品类词。
    # 注意「裤子」历史 8 条里 4 条是住房-家电家具（裤架/收纳类噪声）、「裙子」仅 1 条且归旅行-买东西，
    # 这两个是用户点名要的，故保留但在规则表备注里标注了风险。
    ("袜子", APPAREL_TARGET),
    ("外套", APPAREL_TARGET),
    ("裤子", APPAREL_TARGET),
    ("裙子", APPAREL_TARGET),
    ("上衣", APPAREL_TARGET),      # 11/11 服饰-衣服
    ("T恤", APPAREL_TARGET),       # 3/3
    ("短裤", APPAREL_TARGET),      # 7 条中 5 条 服饰-衣服
    ("衬衫", APPAREL_TARGET),      # 3/3
    ("毛衣", APPAREL_TARGET),      # 3/3
    ("打底衫", APPAREL_TARGET),    # 5/5
    # 2026-12-13 用户指定泛化：「所有收纳相关的东西都分类为家电家具」。
    # 注意历史里含「收纳」的 28 条只有 13 条(46%)是 住房-家电家具，其余分散在
    # 日用百货(5)/汽车用品(3)/宠物(2)/意外收入(2)/家居饰品/运动/娱乐；
    # 按用户要求统一归家电家具，未来遇到汽车收纳箱、宠物储粮桶等需再微调。
    ("收纳", "家电家具"),
]
# 明确不采纳：充电宝（历史 19 条里 16 条是水电费）、户外 / 露营 / 徒步 / 登山 / 背包（跨多类）、
# 天幕（含娱乐-电影&演出）、折叠椅（日用百货）、帽 / 手套（噪声大）、窗帘（二级冲突）、小鲨（含宠物）。

# --------------------------------------------------------------- 语义覆盖词
# 优先级：低于历史记忆，高于普通关键词规则（不受「长词优先」排序影响）。
# 用于「商品名里带某个类别词就必须归该类」的场景。
# 2026-12-13 用户指定：「霍曼宠物…有宠物两个字，要分类为宠物」——
# 该商品同时含「收纳」，若按普通关键词的长度排序会被「收纳→家电家具」抢走。
# 「宠物」是 iCost 一级分类（岁岁126/暮暮年年84/冬冬38/二级空74），
# 历史备注含「宠物」的 115 条里 96% 归宠物一级，写一级名有依据。
OVERRIDE_RULES: list[tuple[str, str]] = [
    ("宠物", "宠物"),
]

# 「一淘签到奖励」这类 0.01 元收入，历史 53 条的二级分类全部为空
# （一级是 转账红包 / 意外收入 / 红包），按「分类写二级分类」口径应留空。
# 故不为其建规则，显式列在这里便于日后复核。
INTENTIONALLY_BLANK = ("一淘签到奖励", "签到奖励")


@dataclass
class Rule:
    kw: str
    cat: str
    hits: int = 0
    conf: float = 0.0
    source: str = "规则表"

    @property
    def order(self) -> tuple:
        # 关键词长度降序 → 置信度降序 → 命中数降序
        return (-len(self.kw), -self.conf, -self.hits)


# ------------------------------------------------------------------ 工具函数
def nl_of(line: str) -> str:
    if line.endswith("\r\n"):
        return "\r\n"
    if line.endswith("\n"):
        return "\n"
    return ""


def split_fields(body: str) -> list[str]:
    """原文件无引号，直接逗号切分最快且字节级等价；遇到引号才退回 csv.reader。"""
    if '"' not in body:
        return body.split(",")
    return next(csv.reader(io.StringIO(body)))


def norm(s: str) -> str:
    """归一化备注：去掉空白、数字、标点，保留中日英字符，用于相似度比较。"""
    return re.sub(r"[\s\d\W_]+", "", s.lower())


def bigrams(s: str) -> set[str]:
    return {s[i : i + 2] for i in range(len(s) - 1)} or {s}


def similarity(g: set[str], h: set[str]) -> float:
    return len(g & h) / len(g | h) if (g | h) else 0.0


# ------------------------------------------------------------------ 规则加载
def load_rules(path: Path | None) -> list[Rule]:
    rules: list[Rule] = []
    if path and path.exists():
        try:
            import openpyxl
        except ImportError:
            print("[warn] 未安装 openpyxl，跳过规则表；仅使用内置调试规则", file=sys.stderr)
        else:
            wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
            ws = wb["规则表"]
            for row in ws.iter_rows(min_row=2, values_only=True):
                kw, cat = row[1], row[2]
                adopt, override = row[8], row[9]
                if not kw or str(adopt).strip() != "采用":
                    continue
                rules.append(
                    Rule(
                        kw=str(kw).strip().lower(),
                        cat=str(override).strip() if override else str(cat).strip(),
                        hits=int(row[4] or 0),
                        conf=float(row[6] or 0),
                    )
                )
            print(f"[info] 规则表载入 {len(rules)} 条（{path.name}）")
    # 内置调试规则：若已同步进规则表则跳过，避免重复
    seen = {(r.kw, r.cat) for r in rules}
    added = 0
    for kw, cat in EXTRA_RULES:
        key = (kw.lower(), cat)
        if key in seen:
            continue
        rules.append(Rule(kw=kw.lower(), cat=cat, hits=0, conf=0.0, source="调试新增"))
        seen.add(key)
        added += 1
    print(f"[info] 内置调试规则补充 {added} 条（已同步进规则表的会跳过），合计 {len(rules)} 条")
    return rules


# ------------------------------------------------------- 历史账单记忆（可选）
class History:
    def __init__(self, path: Path | None):
        self.by_order: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
        self.grams: list[tuple[set[str], str]] = []
        self.loaded = False
        if not path or not path.exists():
            print("[info] 未提供 iCost 历史账单，跳过历史记忆层")
            return
        try:
            import openpyxl
        except ImportError:
            print("[warn] 未安装 openpyxl，跳过历史记忆层", file=sys.stderr)
            return
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        ws = wb["收支账单"]
        it = ws.iter_rows(values_only=True)
        hdr = next(it)
        H = {v: i for i, v in enumerate(hdr)}
        n = 0
        for r in it:
            if not r[H["日期"]]:
                continue
            note = str(r[H["备注"]] or "")
            l2 = str(r[H["二级分类"]] or "")
            if not note:
                continue
            n += 1
            for m in re.findall(r"P\d{15,}", note):
                self.by_order[m][l2] += 1
            if l2:
                self.grams.append((bigrams(norm(note)), l2))
        self.loaded = True
        print(f"[info] 历史账单载入 {n} 条、{len(self.by_order)} 个订单号、{len(self.grams)} 条带二级分类备注")

    def lookup(self, fields: list[str]) -> tuple[str | None, str]:
        """返回 (二级分类, 命中方式)。订单号精确优先，其次备注相似众数。

        备注相似会尝试两种文本：① 交易对方 + 商品说明（原口径，保留优先）
        ② 仅商品说明。原因是对方名会稀释相似度，例如「成都自如生活 +
        自如租房CDZZCWZ82610220627」只有 0.667，去掉对方后可达 1.0。
        """
        for m in re.findall(r"P\d{15,}", fields[4]):
            if m in self.by_order:
                cat = self.by_order[m].most_common(1)[0][0]
                if cat:
                    return cat, "历史·订单号"
        if not self.grams:
            return None, ""
        for label, text in (("备注", fields[2] + " " + fields[4]), ("商品备注", fields[4])):
            g = bigrams(norm(text))
            cand = []
            for hg, l2 in self.grams:
                j = similarity(g, hg)
                if j >= SIM_THRESHOLD:
                    cand.append((j, l2))
            if not cand:
                continue
            cand.sort(key=lambda x: -x[0])
            cat = collections.Counter(l2 for j, l2 in cand).most_common(1)[0][0]
            return (cat or None), f"历史·{label}{cand[0][0]:.2f}"
        return None, ""


# ------------------------------------------------------------------ 分类决策
def is_excluded(f: list[str]) -> bool:
    if f[1] in EXCLUDE_CATEGORIES:
        return True
    text = f[2] + " " + f[4]
    return any(k in text for k in EXCLUDE_KEYWORDS) or "保险" in f[2]


def classify(
    f: list[str],
    rules: list[Rule],
    history: History,
    fallback: dict[str, str],
    keep_original: bool,
) -> tuple[str, str]:
    """五层优先级，命中即停止。返回 (写入值, 来源)。"""
    # 1 历史账单记忆
    cat, how = history.lookup(f)
    if cat:
        return cat, how
    text = (f[2] + " " + f[4]).lower()
    # 2 语义覆盖词：优先于普通关键词，不受长词排序影响
    for kw, val in OVERRIDE_RULES:
        if kw in text:
            return val, f"覆盖·{kw}"
    # 3 关键词规则
    hit = [r for r in rules if r.kw in text]
    if hit:
        hit.sort(key=lambda r: r.order)
        return hit[0].cat, f"规则·{hit[0].source}·{hit[0].kw}"
    # 4 支付宝原分类兜底（命中例外词则跳过，保守留空）
    if f[1] in fallback:
        excepts = FALLBACK_EXCEPT.get(f[1], ())
        if any(w in text for w in excepts):
            return "", "兜底例外·留空"
        return fallback[f[1]], f"兜底·{f[1]}"
    # 5 留空（或对照实验时保留原值）
    if keep_original:
        return f[1], "保留原值"
    return "", "留空"


# ------------------------------------------------------------------ 主流程
def run(args: argparse.Namespace) -> int:
    src = Path(args.input)
    if not src.exists():
        print(f"[error] 找不到输入文件：{src}", file=sys.stderr)
        return 1
    raw = src.read_bytes()
    try:
        text = raw.decode(ENC)
    except UnicodeDecodeError as e:
        print(f"[error] 不是 {ENC} 编码：{e}", file=sys.stderr)
        return 1

    lines = text.splitlines(keepends=True)
    try:
        hi = next(i for i, l in enumerate(lines) if l.startswith(HEADER_PREFIX))
    except StopIteration:
        print("[error] 找不到表头行（以「交易时间,」开头），可能不是支付宝账单", file=sys.stderr)
        return 1

    rules = load_rules(Path(args.rules) if args.rules else None)
    history = History(Path(args.history) if args.history else None)

    stats: collections.Counter = collections.Counter()
    report: list[dict] = []
    bad_fields = 0

    # ---- 第一遍：解析 + 四层决策（先不写文件，便于后面做跨行关联） ----
    items: list[dict] = []
    for ln in range(hi + 1, len(lines)):
        line = lines[ln]
        nl = nl_of(line)
        body = line[: -len(nl)] if nl else line
        if not body.strip():
            continue
        f = split_fields(body)
        it: dict = {"ln": ln + 1, "f": f, "nl": nl, "raw": line, "cat": "", "how": ""}
        if len(f) != N_FIELDS:
            bad_fields += 1
            print(f"[warn] 第 {ln + 1} 行字段数 {len(f)} ≠ {N_FIELDS}，原样保留")
            it["passthrough"] = True
            items.append(it)
            continue
        stats["总笔数"] += 1
        if not args.keep_excluded and is_excluded(f):
            stats["剔除(理财/保险)"] += 1
            it["drop"] = True
            items.append(it)
            continue
        it["cat"], it["how"] = classify(f, rules, history, FALLBACK, args.keep_original)
        items.append(it)

    # ---- 第二遍：退款跟随原订单 ----
    # 支付宝退款单的商品说明是「退款-」+ 原订单商品说明，去掉前缀后精确匹配。
    # 仅补「仍留空」的退款行，不覆盖已有分类（如羽绒服退款已被规则判为衣服）。
    order_cat: dict[str, str] = {}
    for it in items:
        if it.get("drop") or it.get("passthrough") or not it["cat"]:
            continue
        d = it["f"][4]
        if not d.startswith("退款-"):
            order_cat.setdefault(d.strip(), it["cat"])
    followed = 0
    for it in items:
        if it.get("drop") or it.get("passthrough") or it["cat"]:
            continue
        d = it["f"][4]
        if d.startswith("退款-"):
            c = order_cat.get(d[len("退款-") :].strip())
            if c:
                it["cat"], it["how"] = c, "退款跟随原订单"
                followed += 1
    stats["退款跟随"] = followed

    # ---- 第三遍：写出 + 统计 + 逐笔报告 ----
    out_lines = lines[: hi + 1]          # 说明行 + 表头，原样保留
    for it in items:
        if it.get("drop"):
            continue
        if it.get("passthrough"):
            out_lines.append(it["raw"])
            continue
        f, cat, how = it["f"], it["cat"], it["how"]
        stats["保留笔数"] += 1
        stats[f"来源·{how.split('·')[0]}"] += 1
        if cat:
            stats["已分类"] += 1
        else:
            stats["留空"] += 1
        report.append({"行": it["ln"], "原分类": f[1], "写入": cat, "来源": how,
                       "收支": f[5], "金额": f[6], "对方": f[2], "商品": f[4], "命中": bool(cat)})
        f[CAT_IDX] = cat
        out_lines.append(",".join(f) + it["nl"])

    dst = Path(args.output) if args.output else src.with_name(src.stem + "_分类整理.csv")
    dst.write_bytes("".join(out_lines).encode(ENC))

    # round-trip 校验：表头与说明行字节不变、列数不变
    chk = dst.read_bytes().decode(ENC).splitlines(keepends=True)
    assert chk[: hi + 1] == lines[: hi + 1], "说明行/表头被改动"
    for c in chk[hi + 1 :]:
        n = nl_of(c)
        assert len(split_fields(c[: -len(n)] if n else c)) == N_FIELDS, "列数异常"

    print("\n=== 统计 ===")
    for k, v in stats.items():
        print(f"  {k}: {v}")
    print(f"  字段数异常行: {bad_fields}")
    print(f"  输出: {dst}  ({dst.stat().st_size} 字节, {len(chk) - hi - 1} 笔数据)")
    if stats["留空"]:
        print("\n=== 留空清单（需人工确认） ===")
        for x in report:
            if not x.get("命中", True) and "写入" in x:
                print(f"  行{x['行']} | 原={x['原分类']} | {x['金额']} | {x['商品'][:50]}")
    if args.report:
        Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n逐笔报告: {args.report}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="把支付宝账单的交易分类改写成 iCost 二级分类名")
    ap.add_argument("--input", default=str(DEFAULT_INPUT), help="支付宝 CSV（GB18030）")
    ap.add_argument("--output", default=None, help="输出路径，默认同目录 <原名>_分类整理.csv")
    ap.add_argument("--rules", default=str(DEFAULT_RULES), help="账单分类规则表.xlsx；传空字符串可只用内置规则")
    ap.add_argument("--history", default=str(DEFAULT_HISTORY), help="iCost 导出 xlsx（历史记忆层）；传空字符串可跳过")
    ap.add_argument("--keep-excluded", action="store_true", help="不剔除基金定投/保险/余额宝资金流转")
    ap.add_argument("--keep-original", action="store_true", help="未命中时保留支付宝原分类（对照实验用，正式导出不建议）")
    ap.add_argument("--report", default=None, help="导出逐笔决策明细 JSON")
    return run(ap.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
