"""Pure H14 prefix validation. Consumes snapshots, not documents. No setters or command access."""

from copy import deepcopy
from math import dist, isfinite
from eng import require
from t30_engine.checks import validate_snapshot, close_xyz
from hmac import compare_digest
from t30_engine.air import vec, dot
from t30_local.model import fingerprint

from . import QUEUE


def same(a, b):
    return compare_digest(fingerprint(a), fingerprint(b))


def get(s, c):
    h = c["handle"]
    key = c["field"]
    if key == "text":
        return s["text"][h]["text"]
    if key == "fields.R28":
        return s["lengths"][h]
    part, name = key.split(".")
    return s["frame"][h][part][name]


def put_local(s, c, v):
    h = c["handle"]
    key = c["field"]
    if key == "text":
        s["text"][h]["text"] = v
    elif key == "fields.R28":
        s["lengths"][h] = v
    else:
        part, name = key.split(".")
        s["frame"][h][part][name] = v


def frozen(s, queue):
    # Only the pinned queue slots are excluded. All remaining measured values stay bit-for-bit stable after normalization.
    local = deepcopy(s)
    for c in queue:
        put_local(local, c, None)
    return fingerprint(local)


def value_match(c, first, last):
    f = c["field"]
    if f == "text":
        return type(first) is str and first == last
    if f.startswith("geometry."):
        return close_xyz(first, last, 0.002)
    return (
        type(first) in (int, float)
        and isfinite(first)
        and (abs(first - last) <= 0.002 if f == "fields.R28" else first == last)
    )


def orientation(reference, now):
    for h, x in reference.items():
        kind = x["kind"]
        if kind not in ("flange", "reducer", "duct", "tee"):
            continue
        a, b = ("START", "END") if kind == "duct" else ("PT0", "PT2")
        g = x["geometry"]
        q = now[h]["geometry"]
        axis = vec(g[a], g[b])
        temp = vec(q[a], q[b])
        require(dot(axis, temp) > 1e-7 and dist(q[a], q[b]) > 0.001, "中间态轴线反转或零长 " + h)
        if kind == "tee":
            da = vec(g[a], g["PT3"])
            db = vec(q[a], q["PT3"])
            c1 = axis[0] * da[1] - axis[1] * da[0]
            c2 = temp[0] * db[1] - temp[1] * db[0]
            require(c1 * c2 > 0, "三通支侧翻转 " + h)


class Prefix:
    def __init__(self, spec, before):
        self.m, self.p, self.want, queue = spec
        require(fingerprint(queue) == QUEUE, "not the pinned H14 queue")
        self.queue = deepcopy(queue)
        self.done = set()
        self.index = 0
        self.closed = False
        require(
            type(before) is dict
            and set(before) == {"frame", "text", "lengths"}
            and len(before["frame"]) == 36
            and len(before["text"]) == 12
            and len(before["lengths"]) == 3,
            "基准范围异常",
        )
        for h, row in before["text"].items():
            require(
                set(row)
                == {
                    "handle",
                    "dxf_class",
                    "object_name",
                    "layer",
                    "fields",
                    "geometry",
                    "ports",
                    "kind",
                    "text",
                    "point",
                }
                and row["kind"] == "text"
                and row["dxf_class"] == "TextEntity"
                and row["ports"] == row["fields"] == row["geometry"] == {},
                "普通文字记录类型不符",
            )
        validate_snapshot(self.m, self.p, self.want, before, False)
        require(
            fingerprint(self.m["frame"])
            == "30a7ec34401a225a175a3347a3695848ff54eecbb06a9bafad998e4b31574bb2"
            and fingerprint(self.want)
            == "e5d714ce22cba11a98d0281494cecf9eda630cb4ea517a9f1d66178c18f534c9",
            "基准或投影改变",
        )
        for h, r in before["frame"].items():
            require(
                type(r["fields"]["RUNTIME"]) is int
                and all(type(v) not in (bool, type(None)) for v in r["fields"].values()),
                "保护字段类型异常",
            )
        require(all(value_match(c, get(before, c), c["before"]) for c in self.queue), "不是逐项锁定原值")
        self.lock = frozen(before, self.queue)
        self.first = deepcopy(before)
        self.current = deepcopy(before)
        self.phases = []
        orientation(self.first["frame"], self.current["frame"])

    def check(self, snap):
        require(frozen(snap, self.queue) == self.lock, "计划外字段、端口、文字位置或对象变化")
        state = set()
        for i, c in enumerate(self.queue):
            value = get(snap, c)
            old = value_match(c, value, c["before"])
            new = value_match(c, value, c["after"])
            require(old != new, "中间态不是唯一原值或目标 " + c["handle"] + "." + c["field"])
            if new:
                state.add(i)
            else:
                require(
                    same(value, get(self.first, c)), "未执行项偏离首帧 " + c["handle"] + "." + c["field"]
                )
        require(self.done <= state, "已确认字段发生回退")
        orientation(self.first["frame"], snap["frame"])
        return state

    def verify_prior(self, step, item, value):
        require(
            not self.closed
            and step == self.index
            and type(step) is int
            and step < len(self.queue)
            and same(item, self.queue[step])
            and same(value, get(self.current, item)),
            "写前实值偏离上一帧，拒绝执行",
        )

    def advance(self, step, observed, was_put):
        require(not self.closed, "校验已终止")
        self.closed = True
        require(
            type(step) is int
            and self.index == step
            and step < len(self.queue)
            and type(was_put) is bool,
            "事件时序错误",
        )
        allowed = step not in self.done
        require(allowed == was_put, "预期写入与跳过不符")
        now = self.check(observed)
        require(step in now, "本项没有到达目标")
        new = sorted(now - self.done - {step})
        require(was_put or not new, "跳过期间出现未解释变化")
        require(all(self.queue[j]["field"] != "text" for j in new), "普通文字提前变动")
        for j in self.done:
            require(
                same(get(observed, self.queue[j]), get(self.current, self.queue[j])),
                "已到位字段回读漂移",
            )
        self.phases.append(
            dict(
                index=step,
                updated=was_put,
                automatic=new,
                confirmed=len(now),
                frame_sha256=fingerprint(observed),
            )
        )
        self.current = deepcopy(observed)
        self.done = now
        self.index += 1
        self.closed = False

    def end(self, last):
        require(not self.closed, "已封存或中止")
        self.closed = True
        require(self.index == len(self.queue) == len(self.done), "计划缺步")
        require(fingerprint(self.current) == fingerprint(last), "末步后读数发生变化")
        validate_snapshot(self.m, self.p, self.want, last, True)
        return dict(
            steps=self.index,
            put=sum(x["updated"] for x in self.phases),
            automatic=sum(len(x["automatic"]) for x in self.phases),
            trace=fingerprint(self.phases),
            last=fingerprint(last),
        )
