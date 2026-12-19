"""Class census for a pinned sample, authorized drawing copy or archived alias. No UI or COM."""

from collections import Counter, defaultdict
from t30_local import model, live
from eng import require
from . import versions


def inventory(source, expected_sha256=None):
    if source in versions.ALIAS:
        m = versions.source(source, expected_sha256)
    else:
        m = model.load(source, expected_sha256)
    count = Counter()
    examples = defaultdict(list)
    layers = Counter()
    known = 0
    issues = []
    for h, row in m["rows"].items():
        if not row["native_record"]:
            continue
        cls = row["dxf_class"]
        count[cls] += 1
        layers[row["layer"]] += 1
        if len(examples[cls]) < 3:
            examples[cls].append(h)
        known += int(cls in live.CLASSES and cls in model.NATIVE)
    total = sum(count.values())
    require(total == m["meta"]["native_count"], "计数不匹配")
    if m["meta"]["units"] != "Millimeters":
        issues.append("单位未证实为毫米")
    if total == 0:
        issues.append("无已识别的顶层天正对象")
    if total > 2400:
        issues.append("超出一次完整映射上限 2400")
    if known != total:
        issues.append("有未映射原生类，拒绝当作完整风路")
    if not count["TCH_DBHVACDUCT"]:
        issues.append("缺送风直管类")
    return dict(
        source=source,
        sha256=m["sha256"],
        units=m["meta"]["units"],
        top_level=len(m["rows"]),
        native=total,
        mapped_class_candidates=known,
        readback=m["meta"]["readback_objects"],
        native_by_class=count.most_common(40),
        other_classes=max(0, len(count) - 40),
        examples={k: examples[k] for k, v in count.most_common(12)},
        top_layers=layers.most_common(10),
        blocking=issues,
        can_write=False,
        scope="顶层 TCH_ 类盘点。未知对象、外参和块内嵌套不视为已读；候选类不能证明运行时类型、有效端口或可编辑性。",
    )
