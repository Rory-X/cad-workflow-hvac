"""Join four read passes by file digest, scope, owner, class, layer, common reactor sets and local handle."""

from collections import Counter
from pathlib import Path
from functools import lru_cache
from eng import BASE, require
from localcad import SHELL
from hvac_stage.store import run_locked, sha
from t30_local.model import fingerprint
from t30_resave import store as base
from t30_recovery import store as layer
from . import codec

SCRIPT = Path(__file__).resolve().with_name("notes.ps1")
PIN = "579c4ac8d29b883746f579a75dcfa2082fe2c6565dce0a7c133c71a78b22b36f"


def stamp(source, key):
    require(
        type(source) is str
        and 0 < len(source) < 500
        and ".." not in Path(source).parts
        and any(Path(source).is_relative_to(BASE / k) for k in ("inbox", "runs")),
        "仅限指定的本机 inbox / runs 副本完整路径",
    )
    p = base.stamp(source, key)
    require(
        p == Path(source) and not any(p.with_suffix(x).exists() for x in (".dwl", ".dwl2")),
        "路径不符或文件存在锁标记",
    )
    require(sha(layer.checked(SCRIPT)) == PIN, "只读桥指纹变化")
    return p


def reactors(s, h, a, b):
    require(
        all(
            type(r) is list
            and len(r) <= 128
            and len(set(r)) == len(r)
            and all(layer.valid(v) for v in r)
            for r in (a, b)
        )
        and set(a) == set(b),
        "公共引用无法交叉核对",
    )
    if s.frame.location(h) == "model":
        x = s.book["heads"].get(h)
        require(
            (not x and not a)
            or (x and set(x["raw_set"]) == set(x["resolved"]) == set(a) and not x["issues"]),
            "公共头两种读取结果不符",
        )
    return base.order(a)


def edge(s, h, t, src_heads, pipes):
    v = s.rows.get(t)
    cls = s.w.headers.get(t)
    failure = None
    if not cls:
        failure = "unknown_target"
    elif cls[1] != "TCH_PIPE":
        failure = "not_pipe"
    elif cls[0] != s.w.headers[h][0]:
        failure = "different_owner"
    elif not v or v["kind"] != "pipe":
        failure = "unreadable_pipe"
    if failure:
        return dict(target=t, status=failure)
    ports = sorted(k for k, p in v["ports"].items() if p == h)
    extra = [name for name in ("auxiliary", "other_references") if h in v.get(name, [])]
    back = h in pipes[t]
    style = (
        "port_backref"
        if len(ports) == 1
        else "ambiguous_ports"
        if ports
        else "nonport_backref"
        if extra or back
        else "outgoing_only"
    )
    return dict(
        target=t,
        status=style,
        pipe_layer=cls[2],
        pipe_hidden=cls[3],
        system=v["fields"].get("SYSTYPE"),
        dn_text=v["fields"].get("DN_LABEL"),
        pipe_points={k: v["geometry"].get(k) for k in ("START", "END")},
        pipe_port_slots=ports,
        pipe_aux=extra,
        origin_reactor=t in src_heads,
        pipe_reactor=back,
    )


def status(cl, u, links):
    if u["lines"]:
        return "sheet_rows"
    if links:
        if any(x["status"] not in ("port_backref", "outgoing_only", "nonport_backref") for x in links):
            return "reference_gap"
        return "annotation_targets" if cl == codec.MULTI else "equipment_targets"
    if any(u["literals"]):
        return "stored_text"
    return "no_literal_or_target"


def entry(s, r, pipes, heads):
    h, cl, ly = r[:3]
    common = dict(
        handle=h,
        owner=r[9],
        scope=s.frame.location(h),
        dxf_class=cl,
        layer=ly,
        hidden=r[10],
        reactors=heads,
        record_sha256=s.frame.hashes[h],
    )
    try:
        u = codec.decode(r, s.profile)
        for line in u["lines"]:
            t = line["legend_handle"]
            if t:
                require(
                    t in s.frame.blocks
                    and s.frame.blocks[t][1] == "definition"
                    and fingerprint(s.frame.blocks[t][0]) == line["legend_name_sha256"],
                    "legend block identity",
                )
    except ValueError as ex:
        return dict(**common, state="rejected", reason=str(ex)[:96], literals=[], links=[], lines=[])
    links = [edge(s, h, t, heads, pipes) for t in u["targets"]]
    return dict(
        **common, state=status(cl, u, links), literals=u["literals"], links=links, lines=u["lines"]
    )


def summarize(s, notes):
    byclass = {}
    for k in codec.CLASSES:
        group = [v for v in notes.values() if v["dxf_class"] == k]
        targets = [t for v in group for t in v["links"]]
        lines = [r for v in group for r in v["lines"]]
        byclass[k] = dict(
            records=len(group),
            scopes=base.counts(v["scope"] for v in group),
            states=base.counts(v["state"] for v in group),
            nonempty_slots=sum(bool(x) for v in group for x in v["literals"]),
            rows=len(lines),
            checked_legends=sum(bool(line["legend_handle"]) for line in lines),
            references=len(targets),
            link_states=base.counts(t["status"] for t in targets),
            distinct_target_handles=len({t["target"] for t in targets}),
            multiplicity=base.counts(str(n) for n in Counter(t["target"] for t in targets).values()),
        )
    states = base.counts(v["state"] for v in notes.values())
    projected = sum(
        states.get(k, 0)
        for k in ("stored_text", "sheet_rows", "annotation_targets", "equipment_targets")
    )
    return dict(
        profile=s.profile,
        units=s.frame.units,
        all_tch=len(s.frame.native),
        existing_field_records=len(s.rows),
        existing_rejected=len(s.rejected),
        outside_both=len(s.frame.native - set(s.rows) - set(s.rejected) - set(notes)),
        additional_records=len(notes),
        supplemental_evidence=projected,
        no_usable_projection=len(s.frame.native) - len(s.rows) - projected,
        states=states,
        by_class=byclass,
    )


class Index:
    def __init__(self, s, raw):
        self.s = s
        require(
            raw["sha256"] == s.key == s.frame.key
            and raw["version"] == "AC1032"
            and raw["units"] == s.frame.units
            and raw["top"] == s.frame.top
            and raw["model"] == s.frame.model
            and raw["total"] == s.frame.summary["owned_entities"],
            "读桥范围不一致",
        )
        require(
            all(type(raw[k]) is list and len(raw[k]) <= 16000 for k in ("items", "pipes")), "记录预算"
        )
        pipes = {}
        notes = {}
        for row in raw["pipes"]:
            require(type(row) is list and len(row) == 6, "管路公共头格式")
            h, b, ly, hide, a, z = row
            require(
                layer.valid(h)
                and h not in pipes
                and type(hide) is bool
                and (b, "TCH_PIPE", ly, hide) == s.w.headers.get(h),
                "管路身份",
            )
            pipes[h] = reactors(s, h, a, z)
        require(
            pipes.keys() == {h for h in s.frame.native if s.w.headers[h][1] == "TCH_PIPE"},
            "管路索引缺失",
        )
        for r in raw["items"]:
            require(type(r) is list and len(r) == 13, "未识别的读桥记录")
            h, cl, ly = r[:3]
            require(
                layer.valid(h)
                and h not in notes
                and cl in codec.CLASSES
                and type(r[10]) is bool
                and s.w.headers.get(h) == (r[9], cl, ly, r[10])
                and h in s.frame.native
                and h not in s.w.records,
                "记录身份不符或重复",
            )
            notes[h] = entry(s, r, pipes, reactors(s, h, r[11], r[12]))
        require(
            notes.keys() == {h for h in s.frame.native if s.w.headers[h][1] in codec.CLASSES},
            "读取记录与范围不相符",
        )
        self.notes = {k: notes[k] for k in base.order(notes)}
        self.summary = summarize(s, self.notes)
        self.digest = fingerprint(self.notes)

    def meta(self):
        return self.s.meta() | dict(notes_sha256=self.digest)


@lru_cache(maxsize=2)
def supplement(s_path, key):
    return run_locked(
        [
            str(SHELL),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(SCRIPT),
            "-Drawing",
            str(s_path),
            "-Fingerprint",
            key,
        ],
        seconds=190,
    )


@lru_cache(maxsize=2)
def _load(p, key):
    s = base.load(p.as_posix(), key)
    return Index(s, supplement(p, key))


def load(source, key):
    p = stamp(source, key)
    with base.LOCK:
        require(stamp(source, key) == p, "等待期间文件已变化")
        obj = _load(p, key)
    require(obj.s.path == stamp(source, key) and obj.s.key == key, "读回指纹不一致")
    return obj
