"""Version-locked DWG read followed by a bounded INSERT walk. Xrefs are never fetched."""

from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
import re
import math
from eng import BASE, require
from hvac_stage.store import run_locked, sha, regular
from localcad import SHELL
from t30_local import model
from t30_labels import family
from t30_disk import store, codec
from . import VERSION, geometry as g

BRIDGE = Path(__file__).resolve().with_name("placement.ps1")
PIN = "f8b02dff1ff6448989a7af0ce06d953a321bbed7d4938f6d2ea1ea1828539d96"
DLL = "35dd60d4f18ac6eedf5caf70e279ec572b34548993aaf2b50c8a2bdeaa4ef1f5"
TITLE = "TCH_DRAWINGNAME"
SUPPORTED = codec.TYPES | {TITLE}
MAX_INSTANCES = 100000
MAX_HOPS = 24
LIMITS = "顶层、实体所属块、INSERT 链和布局分开统计。不搜索外参、不展开视口/动态状态/裁剪边界、不推断可见性、图层打印或安装数量。字段为磁盘局部原值；位置变换不重算断面、方向或流量。"


def name(s):
    return type(s) is str and 0 < len(s) <= 512 and not any(ord(v) < 32 for v in s)


def valid(h):
    return model.handle(h) == h and not h.startswith("0")


def integer(n, upper=400000):
    return type(n) is int and 0 <= n <= upper


def number(h):
    return int(h, 16)


def decode(row, version):
    cl = row[1]
    b = codec.Bits(row[4], row[3], True)
    if version == "AC1032" and b.bs() == 32:
        if cl != TITLE:
            return family.decode(row)
        require(
            row[3] == 523 and b.data.startswith(family.HEADER) and row[7] <= 65536,
            "unknown title structure",
        )
        t = codec.Bits(row[8], row[7])
        a, e, meta, title, scale = (t.string(True) for _ in range(5))
        require(
            a == codec.BEGIN
            and e == codec.END
            and re.fullmatch(r"\{[a-fA-F0-9-]{36}\}", meta)
            and codec.safe_label(title)
            and title
            and re.fullmatch(r"[1-9][0-9]{0,3}:[1-9][0-9]{0,4}", scale),
            "title format",
        )
        b.pos = 389
        pt = b.point()
        require(b.pos == row[3], "title point")
        obj = codec.base(row[0], cl, row[2], "drawing_name", 32)
        obj.update(fields=dict(title=title, scale=scale), geometry=dict(PT0=pt))
        return obj
    return codec.decode_record(row, version)


def check(source, expected):
    p, k = store.disk_source(source, model.valid_hash(expected))
    require(sha(BRIDGE) == PIN and sha(regular(BASE / "bin/ACadSharp.dll")) == DLL, "块读取器变更")
    return p, k


@lru_cache(maxsize=2)
def _load(p, key):
    d = run_locked(
        [
            str(SHELL),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(BRIDGE),
            "-Drawing",
            str(p),
            "-Fingerprint",
            key,
        ],
        seconds=185,
    )
    require(d["sha256"] == key, "图纸被替换")
    return World(d)


def load(source, key):
    p, k = check(source, key)
    s = _load(p, k)
    require(check(source, key) == (p, k), "图纸读取时变化")
    return s


def validate_insert(v, blocks, layers):
    require(type(v) is list and len(v) == 14, "插入结构无效")
    h, owner, target, layer, p, scale, theta, normal, nr, nc, dr, dc, hide, clip = v
    require(
        valid(h)
        and owner in blocks
        and target in blocks
        and layer in layers
        and g.vector(p)
        and g.vector(scale, 1e8)
        and min(map(abs, scale)) > 1e-9
        and g.num(theta, 1e4)
        and g.vector(normal, 2.0)
        and abs(math.hypot(*normal) - 1) < 1e-6,
        "块标识、比例、图层、角度或法线无效",
    )
    require(
        integer(nr, 10000)
        and integer(nc, 10000)
        and 0 < nr * nc <= 10000
        and g.num(dr)
        and g.num(dc)
        and type(hide) is type(clip) is bool,
        "阵列超限或格式错误",
    )
    require((nr == 1 or abs(dr) > 1e-8) and (nc == 1 or abs(dc) > 1e-8), "零间距重叠阵列未核")


class World:
    def __init__(self, raw):
        self.key = model.valid_hash(raw["sha256"])
        self.model = raw["model"]
        self.units = raw["units"]
        self.version = raw["version"]
        self.layers = {}
        self.blocks = {}
        self.spaces = {}
        self.ins = {}
        self.forward = defaultdict(list)
        self.backward = defaultdict(set)
        self.groups = defaultdict(list)
        self.objects = {}
        self.regions = defaultdict(list)
        self.suppressed = Counter()
        self.headers = {}
        self.records = {}
        self.streams = {}
        self.structure_hash = model.fingerprint(
            {
                k: raw[k]
                for k in (
                    "spaces",
                    "layers",
                    "blocks",
                    "top",
                    "model",
                    "total",
                    "lines",
                    "native",
                    "inserts",
                    "unknown",
                    "units",
                    "version",
                )
            }
        )
        self.unknown = raw["unknown"]
        self.total = raw["total"]
        self.top = raw["top"]
        require(
            self.version in ("AC1015", "AC1018", "AC1021", "AC1032")
            and name(self.units)
            and integer(self.top, 150000)
            and integer(self.total)
            and integer(self.unknown),
            "图纸范围超限",
        )
        require(
            0 < len(raw["blocks"]) <= 15000
            and 0 < len(raw["spaces"]) <= 250
            and 0 < len(raw["layers"]) <= 12000
            and len(raw["inserts"]) <= 95000
            and len(raw["native"]) <= 65000
            and len(raw["selected"]) <= 16000
            and len(raw["lines"]) <= 120000,
            "索引过大",
        )
        for layer, flags, on, plot in raw["layers"]:
            require(
                name(layer)
                and layer not in self.layers
                and integer(flags)
                and type(on) is type(plot) is bool,
                "图层无效",
            )
            self.layers[layer] = (flags, on, plot)
        self.inverse_missing = {}
        self.unseen = {}
        self.missing_owners = []
        budget = 0
        for item in raw["blocks"]:
            bid, n, base, flags, foreign, dyn, ct, refs, nowned, missing, extra = item
            budget += len(refs)
            require(
                valid(bid)
                and bid not in self.blocks
                and name(n)
                and g.vector(base)
                and integer(flags)
                and type(foreign) is type(dyn) is bool
                and type(refs) is list
                and budget <= 180000
                and len(refs) == len(set(refs))
                and all(valid(h) for h in refs),
                "块定义重复或无效",
            )
            require(
                all(integer(num) for num in (ct, nowned, missing, extra))
                and nowned - missing == ct - extra
                and ct >= extra,
                "块记录覆盖数不符",
            )
            if not self.version == "AC1015" and (missing or extra):
                self.missing_owners.append(bid)
            self.blocks[bid] = item
        for bid, n, paper in raw["spaces"]:
            require(
                bid in self.blocks
                and bid not in self.spaces
                and name(n)
                and type(paper) is bool
                and paper == (bid != self.model),
                "布局主块、名称或范围不符",
            )
            self.spaces[bid] = n
        require(
            self.model in self.spaces
            and self.blocks[self.model][6] == self.top
            and sum(t[6] for t in self.blocks.values()) == self.total,
            "顶层或全图总数不一致",
        )
        seen = set(self.blocks)
        sizes = Counter()

        def bind(h, o, layer, invisible):
            require(
                valid(h)
                and h not in seen
                and o in self.blocks
                and layer in self.layers
                and type(invisible) is bool,
                "句柄、图层或所属块不一致",
            )
            seen.add(h)
            sizes[o] += 1

        for v in raw["inserts"]:
            validate_insert(v, self.blocks, self.layers)
            h, o, k, layer_name = v[:4]
            bind(h, o, layer_name, v[12])
            require(k not in self.spaces, "INSERT 指向布局根")
            self.ins[h] = v
            self.forward[o].append(h)
            self.backward[k].add(h)
        for b, row in self.blocks.items():
            ref = set(row[7])
            actual = self.backward[b]
            missing = actual - ref
            unseen = ref - actual
            if missing:
                self.inverse_missing[b] = sorted(missing)
            if unseen:
                self.unseen[b] = sorted(unseen)
        for h, o, cl, layer_name, hide in raw["native"]:
            bind(h, o, layer_name, hide)
            require(name(cl) and cl.startswith("TCH_"), "非天正类别")
            self.headers[h] = (o, cl, layer_name, hide)
        for h, o, layer_name, hide, a, b in raw["lines"]:
            bind(h, o, layer_name, hide)
            require(g.vector(a) and g.vector(b), "直线坐标异常")
            self.headers[h] = (o, "Line", layer_name, hide)
            self.objects[h] = dict(
                handle=h,
                kind="line",
                layer=layer_name,
                dxf_class="Line",
                fields={},
                geometry=dict(START=a, END=b),
                ports={},
                warnings=[],
            )
        require(all(n <= self.blocks[k][6] for k, n in sizes.items()), "超出所属块记录总数")
        pending = {h for h, (_, cl, _, _) in self.headers.items() if cl in SUPPORTED}
        self.rejected = {}
        for row in raw["selected"]:
            require(
                type(row) is list
                and len(row) == 9
                and row[0] in pending
                and self.headers[row[0]][1:3] == tuple(row[1:3]),
                "字段与对象身份不符",
            )
            h = row[0]
            pending.remove(h)
            self.records[h] = model.fingerprint(row)
            try:
                item = self.objects[h] = decode(row, self.version)
                if item.get("layout_tag") == 32 and item["kind"] in (
                    "duct",
                    "terminal",
                    "hvac_dimension",
                ):
                    self.streams[h] = tuple(row)
            except (IndexError, KeyError, ValueError, TypeError, OverflowError) as exc:
                self.rejected[h] = str(exc)[:100] if type(exc) is ValueError else type(exc).__name__
        require(not pending, "未读取全量选定类别")
        for h, (o, cl, layer_name, hide) in self.headers.items():
            self.groups[o].append(h)
        for group in self.groups.values():
            group.sort(key=number)
        for group in self.forward.values():
            group.sort(key=number)
        self.closure = self.reachable()
        self.inverse_skipped = {h for ids in self.inverse_missing.values() for h in ids}
        self.edges_scanned = 0
        self.paths = 0
        self.operations = 0
        for root in sorted(self.spaces, key=number):
            self.walk(root, root, (), g.IDENTITY, "0", (), ())
        self.unplaced = {k for k in self.blocks if k not in self.closure}
        self.summary = self.stats()

    def reachable(self):
        visited = set(self.spaces)
        q = list(self.spaces)
        for k in q:
            for h in self.forward.get(k, ()):
                nxt = self.ins[h][2]
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
        return visited

    def walk(self, root, current, path, matrix, layer, flags, parents):
        require(len(path) <= MAX_HOPS and self.paths < MAX_INSTANCES, "嵌套层数或展开实例超限")
        require(current not in parents, "存在循环块引用，停止定位")
        self.paths += 1
        self.operations += len(self.groups.get(current, ()))
        require(self.operations <= 450000, "展开位置数量超限")
        self.regions[current].append((root, path, matrix, layer, flags))
        for h in self.forward.get(current, ()):
            self.edges_scanned += 1
            require(self.edges_scanned <= 250000, "插入展开超出上限")
            row = self.ins[h]
            dest = row[2]
            block = self.blocks[dest]
            effective = row[3] if row[3] != "0" else layer
            f = list(flags)
            if block[4] or block[5] or row[13]:
                self.suppressed[
                    "external_or_path" if block[4] else "dynamic" if block[5] else "clipped"
                ] += row[8] * row[9]
                continue
            if h in self.inverse_skipped:
                f.append("inverse_missing")
            if dest in self.unseen:
                f.append("incomplete_inverse_set")
            if row[12]:
                f.append("hidden_insert")
            f.extend(self.layer_flags(effective))
            for i in range(row[8]):
                for j in range(row[9]):
                    step = g.placement(row, block[2], i, j)
                    combined = g.chain(matrix, step)
                    self.walk(
                        root,
                        dest,
                        (*path, (h, i, j)),
                        combined,
                        effective,
                        tuple(sorted(set(f))),
                        (*parents, current),
                    )

    def layer_flags(self, k):
        flags, on, plot = self.layers[k]
        return (
            (["frozen"] if flags & 1 else [])
            + (["off"] if not on else [])
            + (["no_plot"] if not plot else [])
            + (["locked"] if flags & 4 else [])
        )

    def entry(self, bid):
        b = self.blocks[bid]
        group = self.groups.get(bid, ())
        tch = [h for h in group if self.headers[h][1] != "Line"]
        bykind = Counter(self.objects[h]["kind"] if h in self.objects else "unread" for h in tch)
        routes = self.regions.get(bid, ())
        inv = set(b[7])
        return dict(
            definition=bid,
            name=b[1],
            base=b[2],
            stored_entities=b[6],
            root=self.spaces.get(bid),
            incoming_insert_handles=len(self.backward[bid]),
            header_insert_handles=len(inv),
            inverse_missing=len(self.inverse_missing.get(bid, ())),
            unseen_inverse=len(self.unseen.get(bid, ())),
            unplaced_in_explicit_graph=bid in self.unplaced,
            no_explicit_use_or_header=not inv and not self.backward[bid] and bid in self.unplaced,
            external_or_path=b[4],
            dynamic=b[5],
            model_paths=sum(k[0] == self.model for k in routes),
            paper_paths=sum(k[0] != self.model for k in routes),
            tch_records=len(tch),
            by_kind=dict(bykind),
        )

    def stats(self):
        tch = [o for o in self.headers if self.headers[o][1] != "Line"]
        by = Counter(self.headers[h][0] for h in tch)
        direct = Counter()
        unplaced = Counter()
        modelled = Counter()
        paper = Counter()
        stored = Counter()
        unread = Counter()
        unsafe = Counter()
        mult = Counter()
        for b, ct in by.items():
            e = self.entry(b)
            stored.update(e["by_kind"])
            if b == self.model:
                direct.update(e["by_kind"])
            if b in self.unplaced:
                unplaced.update(e["by_kind"])
            if b != self.model:
                modelled.update(
                    {k: v * e["model_paths"] for k, v in e["by_kind"].items() if e["model_paths"]}
                )
            if e["paper_paths"]:
                paper.update({k: v * e["paper_paths"] for k, v in e["by_kind"].items()})
            if b not in self.unplaced and not self.regions.get(b):
                unsafe["suppressed_path_records"] += ct
            if e["no_explicit_use_or_header"]:
                mult["no_explicit_use_or_header"] += ct
        unread.update(self.rejected.values())
        guards = []
        if self.units != "Millimeters":
            guards.append("drawing_units_only")
        if self.missing_owners or self.version == "AC1015":
            guards.append("ownership_incomplete_or_legacy")
        if self.suppressed:
            guards.append("skipped_placement_paths")
        if self.inverse_missing or self.unseen:
            guards.append("other_insert_references_unresolved")
        if self.rejected or stored["unread"]:
            guards.append("fields_not_fully_supported")
        if self.unknown:
            guards.append("unmapped_non_tch_entities")
        return dict(
            engine_version=VERSION,
            sha256=self.key,
            version=self.version,
            units=self.units,
            top=self.top,
            total=self.total,
            definitions=len(self.blocks),
            spaces=dict(sorted(self.spaces.items())),
            model=self.model,
            stored_insert_records=len(self.ins),
            direct_inserts=len(self.forward.get(self.model, ())),
            explicit_definition_targets=len([b for b, k in self.backward.items() if k]),
            unique_reachable_blocks_including_spaces=len(self.closure),
            owned_entity_mismatch_blocks=len(self.missing_owners) if self.version != "AC1015" else None,
            unknown_non_tch=self.unknown,
            paths_including_spaces=self.paths,
            unconfirmed_reverse_count=sum(map(len, self.unseen.values())),
            missing_reverse_count=sum(map(len, self.inverse_missing.values())),
            suppressed_paths=dict(self.suppressed),
            distinct_blocks_with_tch=len(by),
            tch_in_unplaced_definitions=sum(unplaced.values()),
            tch_without_direct_or_inverse_use=mult["no_explicit_use_or_header"],
            tch_outside_model_records=len(tch) - by[self.model],
            tch_stored=len(tch),
            tch_model_top=by[self.model],
            tch_model_nested_placements=sum(modelled.values()),
            tch_layout_placements=sum(paper.values()),
            placed_counts=dict(direct + modelled),
            layout_counts=dict(paper),
            unplaced_counts=dict(unplaced),
            stored_counts=dict(stored),
            not_expanded=dict(unsafe),
            field_rejections=dict(unread),
            limitations=guards,
            scope=LIMITS,
            can_write=False,
            can_purge=False,
            physical_quantity_verified=False,
        )
