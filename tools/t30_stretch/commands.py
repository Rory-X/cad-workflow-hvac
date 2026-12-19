"""Three fixed expressions. Refuse any other document, transformed UCS, proxy, selection mismatch or incomplete trace."""

import os
import re
import time
from eng import BASE, require
from t30_project.jobs import item
from .evidence import JOB, MOVING, LONG

ROOT = BASE / "runs" / JOB
OUTPUT = {"stretch": "gesture.txt", "water": "water.txt", "air": "air.txt"}
RIGID = sorted(set(MOVING) - set(LONG))


def quoted(keys):
    require(keys in (RIGID, MOVING), "试件成员无效")
    return "'(" + " ".join('"' + h + '"' for h in keys) + ")"


def geometry_body():
    return (
        "(sssetfirst nil nil) (setq p '(750.0 6050.0 0.0) q '(1975.0 8950.0 0.0)) "
        "(setq req " + quoted(MOVING) + " rigid " + quoted(RIGID) + ") "
        '(foreach z (list (ssget "_C" q p) (ssget "_W" p q)) '
        "(setq a nil i 0) (if z (repeat (sslength z) (setq a (cons (cdr (assoc 5 (entget (ssname z i)))) a) i (1+ i)))) "
        '(prin1 a f) (princ " " f) (setq groups (cons a groups))) '
        "(setq ok T) (foreach z (list (list (car groups) rigid) (list (cadr groups) req)) "
        "(setq a (car z) b (cadr z)) (if (/= (length a) (length b)) (setq ok nil)) "
        "(foreach k a (setq b (vl-remove k b))) (if b (setq ok nil))) "
        '(if (and ok (not (ssget "_X" \'((0 . "ACAD_PROXY_ENTITY")(410 . "Model"))))) (progn '
        '(command "_.STRETCH" "_C" "_non" q "_non" p "" "_non" \'(0.0 0.0 0.0) "_non" \'(-50.0 0.0 0.0)) '
        '(princ "S " f) (setq a nil i 0 z (ssget "_P")) (if z (repeat (sslength z) (setq a (cons (cdr (assoc 5 (entget (ssname z i)))) a) i (1+ i)))) (prin1 a f))) '
    )


def selection_body(stage):
    require(stage in ("air", "water"), "选集种类不明")
    args = (
        '"S" "S" \'(6220.0 8700.0 3000.0) \'(6220.0 8400.0 3000.0)'
        if stage == "water"
        else '"F" \'(2500.0 7000.0 3000.0)'
    )
    return (
        '(sssetfirst nil nil) (command "_.SELECT" (handent "1D8") "") (setq z (ssget "_P")) '
        '(if (and z (= (sslength z) 1) (eq (ssname z 0) (handent "1D8"))) (progn '
        '(princ "1D8 " f) (command "XTXZ" ' + args + ") "
        '(if (and (= (getvar "CMDNAMES") "XTXZ") (= (logand 1 (getvar "CMDACTIVE")) 1)) (command)) '
        '(setq z (ssget "_P") a nil i 0) (if z (repeat (sslength z) (setq a (cons (cdr (assoc 5 (entget (ssname z i)))) a) i (1+ i)))) (prin1 a f) (sssetfirst nil nil))) '
    )


def expression(stage):
    require(stage in OUTPUT, "未知阶段")
    folder = ROOT.as_posix() + "/"
    dest = folder + OUTPUT[stage]
    require(
        folder.isascii() and re.fullmatch("CAD_WORKFLOW_ROOT/runs/stretch-[a-f0-9]{32}/", folder),
        "非锁定位置",
    )
    condition = (
        '(and (= (strcase (getvar "DWGNAME")) "WORK.DWG") '
        '(= (strcase (vl-string-translate "\\\\" "/" (getvar "DWGPREFIX"))) "' + folder.upper() + '") '
        '(= (getvar "CPROFILE") "THvac30V1") (= (getvar "INSUNITS") 4) (= (getvar "TILEMODE") 1) '
        '(= (getvar "WORLDUCS") 1) (not (findfile "' + dest + '")))'
    )
    body = geometry_body() if stage == "stretch" else selection_body(stage)
    cmd = (
        "(if "
        + condition
        + " ((lambda (f / a b p q req rigid k i ok z groups) (if f (progn "
        + body
        + '(princ " DONE" f) (close f))) (princ)) (open "'
        + dest
        + '" "w")))'
    )
    require(
        cmd.isascii()
        and not any(i in cmd for i in "\n\r")
        and len(cmd) < 1900
        and cmd.count("(") == cmd.count(")"),
        "固定命令结构异常",
    )
    return cmd + "\r"


GROUP = r'\((?:"[A-F0-9]{1,16}"\s*)+\)'


def parse(data, stage, expected):
    require(stage in OUTPUT and type(data) is bytes and 0 < len(data) <= 4096, "结果不完整")

    def members(group, allowed):
        keys = re.findall('"([A-F0-9]+)"', group)
        require(len(keys) == len(set(keys)) and sorted(keys) == sorted(allowed), "成员、行数或选区不符")
        return sorted(keys)

    text = data.decode("ascii").strip()
    if stage == "stretch":
        m = re.fullmatch(rf"({GROUP})\s+({GROUP})\s+S\s+({GROUP})\s+DONE", text)
        require(m, "未取得唯一拉伸记录，绝不重发")
        return dict(
            cross=members(m[1], MOVING), inside=members(m[2], RIGID), previous=members(m[3], MOVING)
        )
    m = re.fullmatch(rf"1D8\s+({GROUP})\s+DONE", text)
    require(m and len(expected[stage]) == (7 if stage == "water" else 36), "选集未重置或结果不全")
    return members(m[1], expected[stage])


def post(root, stage, doc, stable, idle, expected):
    require(
        root == ROOT and stage in OUTPUT and bool(doc.ReadOnly) == (stage != "stretch"), "非本次目标文档"
    )
    path = root / OUTPUT[stage]
    cmd = expression(stage)
    stable()
    require(not os.path.lexists(path), "已有同名操作结果")
    doc.PostCommand(cmd)
    end = time.monotonic() + 38
    while time.monotonic() < end:
        time.sleep(0.25)
        try:
            if (
                path.exists()
                and path.stat().st_size > 0
                and item(root, path.name).read_bytes().rstrip().endswith(b"DONE")
            ):
                break
        except PermissionError:
            continue
    else:
        raise ValueError("命令回执未收全，保留现场，禁止补发")
    idle()
    stable()
    return parse(item(root, path.name).read_bytes(), stage, expected)
