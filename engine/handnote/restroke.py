# coding: utf-8
"""印刷轮廓 -> 中轴骨架 -> 笔迹重描（手写字体没有的符号走这里兜底）。

来源：experiments/poc_glyph_restroke.py（已实测），提升为引擎模块。
关键修正：朴素 8 邻域会把细化后骨架的每个拐角算成 3 度交叉点，
笔画被切成 ~2.6px 碎片（实测 nodes=1777 / edges=3195）；
改成「对角邻居只在两个正交中间点都不存在时才算」后 nodes=50 / edges=197。
gain = 随机性总控给的扰动倍率（默认 1.0 即阶段 C 的实测行为）。
"""
import math
import random

import numpy as np
from PIL import Image, ImageDraw

SPUR_PX = 12.0
PAD = 40
GATE_RECALL = 0.96
GATE_PREC = 0.75


def thin(a):
    """Zhang-Suen 细化，输入/输出均为 bool 数组。"""
    a = np.pad(a.astype(np.uint8), 1)
    a = a.copy()
    while True:
        changed = False
        for step in (0, 1):
            p = np.pad(a, 1)
            P2 = p[:-2, 1:-1]; P3 = p[:-2, 2:]; P4 = p[1:-1, 2:]; P5 = p[2:, 2:]
            P6 = p[2:, 1:-1];  P7 = p[2:, :-2]; P8 = p[1:-1, :-2]; P9 = p[:-2, :-2]
            seq = [P2, P3, P4, P5, P6, P7, P8, P9, P2]
            A = np.zeros(a.shape, np.uint8)
            for i in range(8):
                A += ((seq[i] == 0) & (seq[i + 1] == 1))
            B = P2 + P3 + P4 + P5 + P6 + P7 + P8 + P9
            if step == 0:
                c = (a == 1) & (B >= 2) & (B <= 6) & (A == 1) & (P2 * P4 * P6 == 0) & (P4 * P6 * P8 == 0)
            else:
                c = (a == 1) & (B >= 2) & (B <= 6) & (A == 1) & (P2 * P4 * P8 == 0) & (P2 * P6 * P8 == 0)
            if c.any():
                a[c] = 0
                changed = True
        if not changed:
            break
    return a[1:-1, 1:-1]


def label_runs(mask):
    """run-based 连通块标记，返回 int32 标签图。"""
    H, W = mask.shape
    labels = np.zeros((H, W), np.int32)
    parent = [0]

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    prev_runs = []
    cur = 1
    for y in range(H):
        row = mask[y]
        if not row.any():
            prev_runs = []
            continue
        d = np.diff(np.concatenate(([0], row.astype(np.int8), [0])))
        starts = np.where(d == 1)[0]
        ends = np.where(d == -1)[0]
        runs = []
        for s, e in zip(starts, ends):
            cands = [pl for (ps, pe, pl) in prev_runs if s <= pe and ps <= e]
            if cands:
                base = min(cands)
                for c in cands:
                    union(base, c)
                lbl = base
            else:
                lbl = cur
                parent.append(cur)
                cur += 1
            labels[y, s:e] = lbl
            runs.append((s, e, lbl))
        prev_runs = runs
    root = np.array([find(i) for i in range(len(parent))], np.int32)
    return root[labels]


def group_by_label(labels):
    flat = labels.ravel()
    nz = np.nonzero(flat)[0]
    vals = flat[nz]
    order = np.argsort(vals, kind='stable')
    nz = nz[order]; vals = vals[order]
    uniq, idx = np.unique(vals, return_index=True)
    return {int(u): g for u, g in zip(uniq, np.split(nz, idx[1:]))}


def distance_map(mask, max_r=18):
    dist = np.zeros(mask.shape, np.float32)
    cur = mask.copy()
    for k in range(1, max_r + 1):
        er = cur.copy()
        er[1:, :] &= cur[:-1, :]; er[:-1, :] &= cur[1:, :]
        er[:, 1:] &= cur[:, :-1]; er[:, :-1] &= cur[:, 1:]
        er[1:, 1:] &= cur[:-1, :-1]; er[:-1, :-1] &= cur[1:, 1:]
        er[1:, :-1] &= cur[:-1, 1:]; er[:-1, 1:] &= cur[1:, :-1]
        dist[cur & ~er] = k
        cur = er
        if not cur.any():
            break
    dist[cur] = max_r + 1
    return dist


def dilate_sq(mask, r):
    out = mask.copy()
    for _ in range(r):
        t = out.copy()
        t[1:, :] |= out[:-1, :]; t[:-1, :] |= out[1:, :]
        t[:, 1:] |= out[:, :-1]; t[:, :-1] |= out[:, 1:]
        out = t
    return out


def _neighbors(pts):
    """8 邻域，去掉冗余对角：两个正交中间点任一存在时对角连接不计入。"""
    nb = {}
    for (y, x) in pts:
        out = []
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            if (y + dy, x + dx) in pts:
                out.append((y + dy, x + dx))
        for dy, dx in ((-1, -1), (-1, 1), (1, -1), (1, 1)):
            q = (y + dy, x + dx)
            if q not in pts:
                continue
            if (y + dy, x) in pts or (y, x + dx) in pts:
                continue
            out.append(q)
        nb[(y, x)] = out
    return nb


def trace_graph(sk):
    pts = set(zip(*np.where(sk > 0)))
    if not pts:
        return [], {}, {}
    nb = _neighbors(pts)
    nodes = {p for p in pts if len(nb[p]) != 2}
    used = set()
    edges = []

    def walk(start, nxt):
        path = [start, nxt]
        prev, c = start, nxt
        while c not in nodes:
            cand = [q for q in nb[c] if q != prev]
            if not cand:
                break
            prev, c = c, cand[0]
            path.append(c)
        return path

    for p in nodes:
        for q in nb[p]:
            if frozenset((p, q)) in used:
                continue
            path = walk(p, q)
            used.add(frozenset((path[0], path[1])))
            used.add(frozenset((path[-1], path[-2])))
            edges.append(path)

    for p in pts:
        if p in nodes:
            continue
        if any(frozenset((p, q)) in used for q in nb[p]):
            continue
        path = [p]
        prev, c = None, p
        while True:
            cand = [q for q in nb[c] if q != prev and frozenset((c, q)) not in used]
            if not cand:
                break
            prev, c = c, cand[0]
            used.add(frozenset((prev, c)))
            path.append(c)
        if len(path) > 2:
            edges.append(path)
    return edges, nodes, nb


def merge_junctions(edges, nodes):
    def dir_at(edge, at_end):
        pts = edge if at_end == 0 else edge[::-1]
        k = min(len(pts) - 1, 5)
        a, b = pts[0], pts[k]
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy) or 1.0
        return (dx / n, dy / n)

    incident = {}
    for i, e in enumerate(edges):
        for end in (0, 1):
            node = e[0] if end == 0 else e[-1]
            if node in nodes:
                incident.setdefault(node, []).append((i, end))

    merged = [list(e) for e in edges]
    alive = [True] * len(edges)
    for node, inc in incident.items():
        if len(inc) < 3:
            continue
        pairs = []
        for a in range(len(inc)):
            for b in range(a + 1, len(inc)):
                i1, e1 = inc[a]; i2, e2 = inc[b]
                d1 = dir_at(edges[i1], e1); d2 = dir_at(edges[i2], e2)
                pairs.append((d1[0] * d2[0] + d1[1] * d2[1], i1, e1, i2, e2))
        pairs.sort()
        local = set()
        for dot, i1, e1, i2, e2 in pairs:
            if dot > -0.75:
                continue
            if i1 in local or i2 in local or not alive[i1] or not alive[i2]:
                continue
            local.add(i1); local.add(i2)
            s1 = edges[i1] if e1 == 1 else edges[i1][::-1]
            s2 = edges[i2] if e2 == 0 else edges[i2][::-1]
            merged[i1] = s1 + s2[1:]
            alive[i2] = False
    return [m for m, a in zip(merged, alive) if a]


def prune_spurs(edges, nb, thr):
    keep = []
    for e in edges:
        da, db = len(nb[e[0]]), len(nb[e[-1]])
        if len(e) < thr and ((da == 1 and db >= 3) or (db == 1 and da >= 3)):
            continue
        keep.append(e)
    return keep


def rdp(pts, eps):
    if len(pts) < 3:
        return pts
    x1, y1 = pts[0]; x2, y2 = pts[-1]
    dx, dy = x2 - x1, y2 - y1
    L = math.hypot(dx, dy) or 1.0
    best, idx = 0.0, -1
    for i in range(1, len(pts) - 1):
        px, py = pts[i]
        d = abs(dy * px - dx * py + x2 * y1 - y2 * x1) / L
        if d > best:
            best, idx = d, i
    if best > eps:
        return rdp(pts[:idx + 1], eps)[:-1] + rdp(pts[idx:], eps)
    return [pts[0], pts[-1]]


def resample(pts, step):
    out = [pts[0]]
    for i in range(1, len(pts)):
        x0, y0 = pts[i - 1]; x1, y1 = pts[i]
        d = math.hypot(x1 - x0, y1 - y0)
        n = max(1, int(d / step))
        for k in range(1, n + 1):
            t = k / n
            out.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
    return out


def restroke(mask, seed, jitter=True, gain=1.0):
    """把印刷掩膜（L，255=墨迹）重描成手写笔迹，返回 (bool 数组, 统计)。

    抖动单位是「连通块」：一个块一套旋转/缩放/平移，块内笔画只做极小扰动，
    避免上下标、积分上下限这类小字形被抖散。gain 线性放大全部扰动。
    """
    rng = random.Random(seed)
    g = max(0.0, float(gain))
    ink = np.asarray(mask) > 0
    H, W = ink.shape
    sk = thin(ink)
    dist = distance_map(ink)
    labels = label_runs(ink)
    comp_idx = group_by_label(labels)
    sk_idx = group_by_label(np.where(sk > 0, labels, 0))

    edges, nodes, nb = trace_graph(sk)
    edges = prune_spurs(edges, nb, SPUR_PX)
    edges = merge_junctions(edges, nodes)

    edge_by_label = {}
    for e in edges:
        edge_by_label.setdefault(int(labels[e[0]]), []).append(e)

    out = np.zeros((H, W), bool)
    stats = []
    for lab, idx in comp_idx.items():
        ys = idx // W; xs = idx % W
        y0 = max(0, int(ys.min()) - PAD); y1 = min(H, int(ys.max()) + 1 + PAD)
        x0 = max(0, int(xs.min()) - PAD); x1 = min(W, int(xs.max()) + 1 + PAD)
        bh, bw = y1 - y0, x1 - x0
        loc_o = np.zeros((bh, bw), bool)
        loc_o[ys - y0, xs - x0] = True
        ccx = float(xs.mean()) - x0; ccy = float(ys.mean()) - y0

        im = Image.new('L', (bw, bh), 0)
        d = ImageDraw.Draw(im)
        n_st = 0
        if jitter:
            rot = rng.gauss(0, 0.020 * g); sc = 1.0 + rng.gauss(0, 0.025 * g)
            tx, ty = rng.gauss(0, 2.5 * g), rng.gauss(0, 2.5 * g)
        else:
            rot = 0.0; sc = 1.0; tx = ty = 0.0
        ct, st = math.cos(rot), math.sin(rot)

        for e in edge_by_label.get(lab, []):
            pts = [(p[1] - x0, p[0] - y0) for p in e]
            ctrl = rdp(pts, 1.2)
            if len(ctrl) < 2:
                continue
            ctrl = resample(ctrl, 4.0)
            ws = [float(dist[p[0], p[1]]) for p in e]
            wbase = max(2.5, 1.75 * float(np.median(ws)))
            cx = sum(p[0] for p in ctrl) / len(ctrl)
            cy = sum(p[1] for p in ctrl) / len(ctrl)
            if jitter:
                srot = rng.gauss(0, 0.012 * g); ssc = 1.0 + rng.gauss(0, 0.012 * g)
                stx, sty = rng.gauss(0, 1.2 * g), rng.gauss(0, 1.2 * g)
                amp = rng.gauss(0, 0.8 * g); ph = rng.uniform(0, 2 * math.pi); per = rng.uniform(45, 80)
            else:
                srot = 0.0; ssc = 1.0; stx = sty = 0.0; amp = 0.0; ph = 0.0; per = 60.0
            cs, sn = math.cos(srot), math.sin(srot)
            n = len(ctrl)
            q = []
            for i, (x, y) in enumerate(ctrl):
                ux, uy = (x - cx) * ssc, (y - cy) * ssc
                ux, uy = ux * cs - uy * sn + cx + stx, ux * sn + uy * cs + cy + sty
                a = ctrl[max(0, i - 1)]; b = ctrl[min(n - 1, i + 1)]
                nx, ny = b[1] - a[1], -(b[0] - a[0])
                nl = math.hypot(nx, ny) or 1.0
                off = amp * math.sin(2 * math.pi * (i * 4.0) / per + ph) if jitter else 0.0
                noise = 0.7 * g if jitter else 0.0
                ux += nx / nl * off + rng.gauss(0, noise)
                uy += ny / nl * off + rng.gauss(0, noise)
                gx, gy = (ux - ccx) * sc, (uy - ccy) * sc
                q.append((ccx + gx * ct - gy * st + tx, ccy + gx * st + gy * ct + ty))
            for i in range(1, n):
                t = i / (n - 1)
                taper = 0.80 + 0.40 * math.sin(math.pi * min(1.0, t * 1.1)) ** 0.6
                wd = max(2.0, wbase * taper * (1.0 + (rng.gauss(0, 0.06 * g) if jitter else 0.0)))
                d.line((q[i - 1][0], q[i - 1][1], q[i][0], q[i][1]), fill=255, width=int(round(wd)))
                r = wd / 2.0
                d.ellipse((q[i][0] - r, q[i][1] - r, q[i][0] + r, q[i][1] + r), fill=255)
            n_st += 1

        if n_st == 0:
            skp = sk_idx.get(lab)
            if skp is not None and len(skp):
                py = int(skp[0] // W) - y0; px = int(skp[0] % W) - x0
            else:
                py, px = int(ccy), int(ccx)
            r = max(1.8, float(dist[min(H - 1, py + y0), min(W - 1, px + x0)]))
            d.ellipse((px - r, py - r, px + r, py + r), fill=255)
            n_st = 1

        loc_r = np.asarray(im) > 0
        rec = float((loc_o & dilate_sq(loc_r, 6)).sum()) / max(1, int(loc_o.sum()))
        pre = float((loc_r & dilate_sq(loc_o, 6)).sum()) / max(1, int(loc_r.sum()))
        ok = rec >= GATE_RECALL and pre >= GATE_PREC
        if not ok:
            loc_r = loc_o.copy()
        out[y0:y1, x0:x1] |= loc_r
        stats.append({'label': int(lab), 'ink': int(loc_o.sum()), 'strokes': n_st,
                      'recall': round(rec, 4), 'precision': round(pre, 4), 'gate_ok': bool(ok)})
    return out, stats
