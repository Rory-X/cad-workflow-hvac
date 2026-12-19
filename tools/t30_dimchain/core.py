"""Geometry-only witness: a stored XY is not a 3D connection or a shared block instance."""

from collections import defaultdict
from functools import lru_cache
import math
from eng import require
from t30_local.model import fingerprint
from t30_notes import query, store
from . import reader
from t30_resave import store as base
from . import primitive as prim

TOL = 0.15
SERVICES = {"DUCT-" + service + "标注": service for service in ("新风", "送风", "回风", "排风")}


class Grid:
    def __init__(self, s):
        self.points = defaultdict(list)
        self.queries = 0
        for h in base.order(s.rows):
            v = s.rows[h]
            if v["kind"] != "terminal":
                continue
            p = v["geometry"].get("PT0")
            owner, cls, layer, hide = s.w.headers[h]
            require(
                cls == "TCH_DBHEQUIPMENT" and p and len(p) == 3 and all(math.isfinite(x) for x in p),
                "terminal frame",
            )
            self.points[(owner, math.floor(p[0]), math.floor(p[1]))].append(
                dict(handle=h, point=p, layer=layer, hidden=hide, service=v["fields"].get("S3"))
            )

    def test(self, owner, point, layer):
        x, y = point
        service = SERVICES.get(layer)
        options = []
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                pool = self.points.get((owner, math.floor(x) + i, math.floor(y) + j), ())
                self.queries += len(pool)
                require(self.queries <= 2000000, "nearby candidate budget")
                for v in pool:
                    gap = math.dist(point, v["point"][:2])
                    if gap <= TOL:
                        options.append(
                            v
                            | dict(
                                xy_gap=round(gap, 7),
                                layer_service_match=None
                                if not service or not v["service"]
                                else service == v["service"],
                            )
                        )
                        require(len(options) <= 64, "coincident point ambiguity")
        options.sort(key=lambda v: int(v["handle"], 16))
        return dict(
            xy=point,
            match="unique_xy" if len(options) == 1 else "multiple_xy" if options else "no_xy",
            hits=options,
        )


def segment(t, p, q):
    out = t | dict(
        terminal_pair=None,
        terminal_xy_distance=None,
        xy_minus_interval=None,
        service_match=None,
        terminal_z_equal=None,
    )
    if p["match"] != "unique_xy" or q["match"] != "unique_xy":
        return out
    a = p["hits"][0]
    b = q["hits"][0]
    if a["handle"] == b["handle"]:
        return out
    d = math.dist(a["point"][:2], b["point"][:2])
    agrees = [a["layer_service_match"], b["layer_service_match"]]
    return out | dict(
        terminal_pair=[a["handle"], b["handle"]],
        terminal_xy_distance=round(d, 6),
        xy_minus_interval=round(d - t["stored_interval"], 6),
        service_match=all(agrees) if None not in agrees else None,
        terminal_z_equal=a["point"][2] == b["point"][2],
    )


def decode(r, index, grid):
    h = r[0]
    s = index.s
    prior = index.notes[h]
    v = query.small(prior)
    require(
        r[9] == v["owner"] and r[1] == v["dxf_class"] and r[2] == v["layer"] and r[10] == v["hidden"],
        "identity drift",
    )
    try:
        u = prim.decode(r, s.profile)
        alternate = prior["state"] == "rejected"
        if alternate:
            require(
                s.profile == "map32"
                and r[1] == prim.MTEXT
                and prior["reason"] == "unconfirmed data marker"
                and u["header_real"] != 100.0,
                "unconfirmed alternate header",
            )
        else:
            require(prior["literals"] == u["literals"], "literal disagreement")
    except ValueError as exc:
        return v | dict(supported=False, reason=str(exc)[:72])
    out = v | dict(supported=True, alternate_header=alternate, **u)
    if r[1] != prim.DIM:
        return out
    points = u["points_xy"] or [u["anchor"][:2]]
    tests = [grid.test(v["owner"], point, v["layer"]) for point in points]
    out["xy_checks"] = tests
    if u["segments"] is not None:
        out["segments"] = [segment(t, tests[i], tests[i + 1]) for i, t in enumerate(u["segments"])]
    return out


def report(rows):
    good = [v for v in rows if v["supported"]]
    dims = [v for v in good if v["dxf_class"] == prim.DIM]
    seg = [t for v in dims for t in v["segments"] or []]
    coords = [c for v in dims for c in v["xy_checks"]]
    pairs = [t for t in seg if t["terminal_pair"]]
    labels = [t for t in seg if t["literal"] is not None]
    complete = [v for v in dims if v["segments"] and all(t["terminal_pair"] for t in v["segments"])]
    return dict(
        records=len(rows),
        supported=len(good),
        rejected=len(rows) - len(good),
        by_class=base.counts(v["dxf_class"] for v in good),
        alternate_header_count=sum(v["alternate_header"] for v in good),
        dimensions=len(dims),
        explicit_literal_slots=sum(len(v["literals"]) for v in dims),
        chains_with_intervals=sum(v["segments"] is not None for v in dims),
        xy_points=base.counts(c["match"] for c in coords),
        stored_intervals=len(seg),
        full_candidate_chains=len(complete),
        pairs=len(pairs),
        services=base.counts(str(t["service_match"]) for t in pairs),
        different_elevation=sum(not t["terminal_z_equal"] for t in pairs),
        max_xy_interval_gap=max((abs(t["xy_minus_interval"]) for t in pairs), default=None),
        literal_positions=len(labels),
        literal_with_pair=sum(bool(t["terminal_pair"]) for t in labels),
        literal_not_equal=sum(t["interval_minus_literal"] != 0 for t in labels),
    )


def build(index, raw):
    s = index.s
    require(
        s.key == raw["sha256"]
        and s.profile in ("map32", "resaved")
        and raw["units"] == s.frame.units
        and s.w.model == raw["model"],
        "source scope",
    )
    grid = Grid(s)
    rows = {}
    for r in raw["items"]:
        if r[1] not in prim.KINDS:
            continue
        require(r[0] in index.notes and r[0] not in rows, "unknown or repeated object")
        rows[r[0]] = decode(r, index, grid)
    require(
        rows.keys() == {h for h, v in index.notes.items() if v["dxf_class"] in prim.KINDS},
        "omitted record",
    )
    return {h: rows[h] for h in base.order(rows)}


class Frame:
    def __init__(self, index, raw):
        self.notes = index
        self.s = index.s
        self.rows = build(index, raw)
        self.digest = fingerprint(self.rows)
        self.inventory = {
            location: report([v for v in self.rows.values() if v["scope"] == location])
            for location in ("model", "definition", "paper")
        }

    def meta(self):
        return self.notes.meta() | dict(anchor_sha256=self.digest)


@lru_cache(maxsize=2)
def _read(p, key):
    a = store.load(p.as_posix(), key)
    return Frame(a, store.supplement(p, key))


def load(source, key):
    reader.require_parent()
    path = store.stamp(source, key)
    with base.LOCK:
        require(store.stamp(source, key) == path, "source drift")
        x = _read(path, key)
    require(x.s.path == store.stamp(source, key) and x.s.key == key, "version drift")
    return x


def compare_one(x, y):
    out = dict(handle=(x or y)["handle"], keys=[])
    if not x or not y:
        return out | dict(state="added" if y else "removed")
    if any(x[n] != y[n] for n in ("dxf_class", "owner", "scope")):
        return out | dict(state="identity_change")
    if not x["supported"] or not y["supported"]:
        return out | dict(state="unverified")
    keys = ["anchor", "layer", "hidden", "reference_handle", "literals"]
    if x["dxf_class"] == prim.DIM:
        keys += ["aux_xy"]
    different = [n for n in keys if x[n] != y[n]]
    return out | dict(
        state="observed_change" if different else "same_selected_fields",
        keys=different,
        alternate_header=x["alternate_header"] or y["alternate_header"],
    )


def compare(a, b):
    link = query.compare(a.notes, b.notes, "different", None, 0, 1)
    pairs = [
        compare_one(a.rows.get(h), b.rows.get(h)) for h in base.order(a.rows.keys() | b.rows.keys())
    ]
    return dict(
        notes_review_sha256=link["review_sha256"],
        pair_sha256=fingerprint(pairs),
        by_state=base.counts(v["state"] for v in pairs),
        changed_fields=base.counts(k for v in pairs for k in v["keys"]),
        alternate_header_count=sum(v.get("alternate_header", False) for v in pairs),
        intervals_compared=False,
        verified_equivalence=False,
        prior_plan_usable=False,
    ), pairs
