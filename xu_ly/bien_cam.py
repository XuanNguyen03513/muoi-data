"""Biển cấm rẽ, cấm quay đầu, cấm đi thẳng và mũi tên làn đường, lấy từ OpenStreetMap.

Mỗi "điểm nhắc" là một ngã tư nhìn theo MỘT chiều xe đi vào, gồm:
  - tọa độ ngã tư (lat, lon);
  - "duong": đoạn đường dẫn vào ngã tư (khoảng 450 m cuối, theo chiều xe chạy, dạng encoded polyline).
    App chỉ nhắc khi xe đang chạy trên đúng đoạn này, đúng chiều, nên không nhắc nhầm
    cho đường song song hay chiều ngược lại;
  - "cam": các biển cấm áp dụng cho chiều này, kèm khung giờ nếu biển chỉ cấm theo giờ;
  - "lan": mũi tên của từng làn, từ trái sang phải (chỉ giữ khi có làn chỉ được rẽ).

Dữ liệu © những người đóng góp OpenStreetMap, giấy phép ODbL.
"""

import hashlib
import json
import math
import re
from pathlib import Path

import osmium

XE_CHAY = {
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "living_street",
    "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link",
}
CAM = {
    "no_left_turn", "no_right_turn", "no_u_turn", "no_straight_on",
    "only_left_turn", "only_right_turn", "only_straight_on", "only_u_turn",
}
NGAY = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
DO_DAI_TIEP_CAN_M = 450.0
LECH_NOI_DUONG = 40.0      # nối dài đoạn dẫn vào bằng đường liền mạch, đổi hướng không quá 40 độ


# ---------------------------------------------------------------- giờ áp dụng

def doc_ngay(chuoi):
    """'Mo-Fr' -> bit của thứ Hai..thứ Sáu (bit 0 = thứ Hai)."""
    mask = 0
    for phan in re.split(r"\s*,\s*", chuoi.strip()):
        ab = [x.strip() for x in phan.split("-")]
        if not ab or ab[0] not in NGAY:
            continue
        a = NGAY.index(ab[0])
        b = NGAY.index(ab[1]) if len(ab) > 1 and ab[1] in NGAY else a
        i = a
        while True:
            mask |= 1 << i
            if i == b:
                break
            i = (i + 1) % 7
    return mask or 127


_NGAY_RE = r"(?:Mo|Tu|We|Th|Fr|Sa|Su)(?:\s*-\s*(?:Mo|Tu|We|Th|Fr|Sa|Su))?"
_KHUNG_RE = re.compile(
    r"(" + _NGAY_RE + r"(?:\s*,\s*" + _NGAY_RE + r")*)?\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})"
)


def doc_gio(chuoi):
    """'(Mo-Fr 06:00-09:00,16:00-19:30)' -> [[bit ngày, phút bắt đầu, phút kết thúc], ...]. Không đọc được: None."""
    m = re.search(r"\((.*)\)", chuoi)
    noi = m.group(1) if m else chuoi
    kq, mask = [], 127
    for k in _KHUNG_RE.finditer(noi):
        if k.group(1):
            mask = doc_ngay(k.group(1))
        s = int(k.group(2)) * 60 + int(k.group(3))
        e = int(k.group(4)) * 60 + int(k.group(5))
        if e == s:
            kq.append([mask, 0, 1440])
        elif e > s:
            kq.append([mask, s, min(e, 1440)])
        else:   # qua nửa đêm, ví dụ 22:00-06:00
            kq.append([mask, s, 1440])
            kq.append([mask, 0, e])
    return kq or None


def loai_cam(the):
    """Các (loại cấm, giờ) áp dụng cho ô tô con. Biển không theo giờ thì giờ là None."""
    if "motorcar" in (the.get("except") or ""):
        return []
    kq, khong_gio = [], set()
    for k in ("restriction", "restriction:motorcar"):
        for v in (the.get(k) or "").split(";"):
            v = v.strip()
            if v in CAM and v not in khong_gio:
                khong_gio.add(v)
                kq.append((v, None))
    for k in ("restriction:conditional", "restriction:motorcar:conditional"):
        for m in re.finditer(r"(\w+)\s*@\s*(\([^)]*\)|[^;]+)", the.get(k) or ""):
            v = m.group(1)
            gio = doc_gio(m.group(2))
            if v in CAM and v not in khong_gio and gio:
                kq.append((v, gio))
    return kq


# ---------------------------------------------------------------- mũi tên làn

def huong_lan(x):
    toks = {t.strip() for t in x.split(";") if t.strip() and t.strip() != "none"}
    return toks or {"through"}


def can_nhac_lan(lan):
    """Chỉ nhắc khi có cả làn đi thẳng lẫn làn CHỈ được rẽ (dễ đứng nhầm làn)."""
    ds = [huong_lan(x) for x in lan]
    if len(ds) < 2:
        return False
    co_thang = any("through" in s for s in ds)
    chi_re = any("through" not in s and not s <= {"merge_to_left", "merge_to_right"} for s in ds)
    return co_thang and chi_re


# ---------------------------------------------------------------- đọc OSM

class DocQuanHe(osmium.SimpleHandler):
    """Lượt 1: quan hệ type=restriction (from, via, to)."""

    def __init__(self):
        super().__init__()
        self.ds = []
        self.loi = 0

    def relation(self, r):
        the = {t.k: t.v for t in r.tags}
        if the.get("type") != "restriction":
            return
        cam = loai_cam(the)
        if not cam:
            return
        tu = [m.ref for m in r.members if m.type == "w" and m.role == "from"]
        toi = [m.ref for m in r.members if m.type == "w" and m.role == "to"]
        qua_n = [m.ref for m in r.members if m.type == "n" and m.role == "via"]
        qua_w = [m.ref for m in r.members if m.type == "w" and m.role == "via"]
        if len(tu) != 1 or not toi or (not qua_n and not qua_w):
            self.loi += 1
            return
        self.ds.append({"id": r.id, "cam": cam, "tu": tu[0], "toi": toi[0],
                        "qua_n": qua_n[0] if qua_n else None, "qua_w": qua_w})


class DocDuong(osmium.SimpleHandler):
    """Lượt 2: hình dạng các đường ô tô đi được, chiều một chiều, tên; và thẻ mũi tên làn."""

    def __init__(self):
        super().__init__()
        self.duong = {}        # id -> (dãy số hiệu nút, dãy tọa độ, một chiều 1/-1/0, tên)
        self.dau_cuoi = {}     # số hiệu nút đầu/cuối -> các đường
        self.lan = []          # (id đường, chiều 1/-1/0, giá trị turn:lanes)

    def way(self, w):
        hw = w.tags.get("highway")
        if hw not in XE_CHAY:
            return
        try:
            refs = tuple(n.ref for n in w.nodes)
            toa = [(n.location.lat, n.location.lon) for n in w.nodes]
        except osmium.InvalidLocationError:
            return
        if len(refs) < 2:
            return
        ow = w.tags.get("oneway")
        if ow in ("yes", "1", "true"):
            mc = 1
        elif ow == "-1":
            mc = -1
        elif ow == "no":
            mc = 0
        elif hw in ("motorway", "motorway_link") or w.tags.get("junction") in ("roundabout", "circular"):
            mc = 1
        else:
            mc = 0
        ten = w.tags.get("name") or w.tags.get("ref") or ""
        self.duong[w.id] = (refs, toa, mc, ten)
        for r in (refs[0], refs[-1]):
            self.dau_cuoi.setdefault(r, []).append(w.id)
        for k, chieu in (("turn:lanes", 0), ("turn:lanes:forward", 1), ("turn:lanes:backward", -1)):
            v = w.tags.get(k)
            if v:
                self.lan.append((w.id, chieu, v))


# ---------------------------------------------------------------- hình học

def _dai(a, b):
    dy = (b[0] - a[0]) * 110540.0
    dx = (b[1] - a[1]) * 111320.0 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(dx, dy)


def _huong(a, b):
    dy = (b[0] - a[0]) * 110540.0
    dx = (b[1] - a[1]) * 111320.0 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.degrees(math.atan2(dx, dy)) % 360


def _lech(a, b):
    d = abs(a - b) % 360
    return 360 - d if d > 180 else d


def _chuoi_den(dg, wid, nut):
    """Các nút của đường wid theo chiều xe chạy, kết thúc ở nut (nut phải là đầu hoặc cuối đường)."""
    refs, toa, mc, _ = dg.duong[wid]
    if refs[-1] == nut and mc != -1:
        return list(refs), list(toa)
    if refs[0] == nut and mc != 1:
        return list(reversed(refs)), list(reversed(toa))
    return None


def tiep_can(dg, wid, nut, can_m=DO_DAI_TIEP_CAN_M):
    """Đoạn đường dẫn vào nut dọc wid, nối dài ngược lại bằng đường liền mạch cho đủ can_m mét.
    Trả về (dãy tọa độ theo chiều xe chạy, chiều dài) hoặc None."""
    kq = _chuoi_den(dg, wid, nut)
    if not kq:
        return None
    refs, toa = kq
    tong = sum(_dai(toa[i], toa[i + 1]) for i in range(len(toa) - 1))
    cur, ten_goc, buoc = wid, dg.duong[wid][3], 0
    da_qua = set(refs)
    while tong < can_m and buoc < 8 and len(toa) >= 2:
        buoc += 1
        h_ra = _huong(toa[0], toa[1])
        tot = None
        for cid in dg.dau_cuoi.get(refs[0], ()):
            if cid == cur:
                continue
            k = _chuoi_den(dg, cid, refs[0])
            if not k:
                continue
            r2, t2 = k
            if any(x in da_qua for x in r2[:-1]):
                continue
            lech = _lech(_huong(t2[-2], t2[-1]), h_ra)
            if lech > LECH_NOI_DUONG:
                continue
            diem = lech - (20 if ten_goc and dg.duong[cid][3] == ten_goc else 0)
            if tot is None or diem < tot[0]:
                tot = (diem, cid, r2, t2)
        if tot is None:
            break
        _, cur, r2, t2 = tot
        tong += sum(_dai(t2[i], t2[i + 1]) for i in range(len(t2) - 1))
        refs = r2[:-1] + refs
        toa = t2[:-1] + toa
        da_qua.update(r2)
    # Cắt bớt phía xa cho đúng can_m.
    giu, d = [toa[-1]], 0.0
    for i in range(len(toa) - 1, 0, -1):
        s = _dai(toa[i - 1], toa[i])
        if s <= 0:
            continue
        if d + s >= can_m:
            f = (can_m - d) / s
            giu.append((toa[i][0] + (toa[i - 1][0] - toa[i][0]) * f,
                        toa[i][1] + (toa[i - 1][1] - toa[i][1]) * f))
            d = can_m
            break
        giu.append(toa[i - 1])
        d += s
    giu.reverse()
    return giu, d


# ---------------------------------------------------------------- xuất gói

def xuat_bien_cam(pbf, tep, phien_ban, luc_chay, ma_khu_vuc, don_gian_hoa, ma_hoa_polyline):
    """Đọc file OSM của một khu vực, ghi du_lieu/<ma>/bien_cam.json. Trả về (sha256, thống kê)."""
    qh = DocQuanHe()
    qh.apply_file(str(pbf))
    dg = DocDuong()
    dg.apply_file(str(pbf), locations=True, idx="flex_mem")

    muc = {}
    bo_qua = {"quan_he_thieu_thanh_phan": qh.loi, "khong_thay_duong": 0, "nga_tu_giua_duong": 0, "qua_ngan": 0}

    def lay_muc(nut, wid, toa, d):
        k = (nut, wid)
        if k not in muc:
            muc[k] = {
                "id": f"{nut}-{wid}",
                "lat": round(toa[-1][0], 6), "lon": round(toa[-1][1], 6),
                "dai": int(round(d)),
                "duong": ma_hoa_polyline(don_gian_hoa(toa, 3.0)),
                "ten": dg.duong[wid][3],
                "cam": [],
                "lan": None,
            }
        return muc[k]

    for q in qh.ds:
        if q["tu"] not in dg.duong:
            bo_qua["khong_thay_duong"] += 1
            continue
        nut = q["qua_n"]
        if nut is None:
            fr = dg.duong[q["tu"]][0]
            for e in (fr[-1], fr[0]):
                if any(v in dg.duong and e in dg.duong[v][0] for v in q["qua_w"]):
                    nut = e
                    break
        if nut is None:
            bo_qua["khong_thay_duong"] += 1
            continue
        tc = tiep_can(dg, q["tu"], nut)
        if tc is None:
            bo_qua["nga_tu_giua_duong"] += 1
            continue
        toa, d = tc
        if d < 15:
            bo_qua["qua_ngan"] += 1
            continue
        m = lay_muc(nut, q["tu"], toa, d)
        ten_toi = dg.duong[q["toi"]][3] if q["toi"] in dg.duong else ""
        for loai, gio in q["cam"]:
            m["cam"].append({"loai": loai, "gio": gio, "vao": ten_toi, "nguon": f"osm r{q['id']}"})

    so_lan = 0
    for wid, chieu, v in dg.lan:
        refs, _, mc, _ = dg.duong[wid]
        if chieu == 0:
            chieu = mc
        if chieu == 0 or (chieu == 1 and mc == -1) or (chieu == -1 and mc == 1):
            continue
        lan = [x.strip() for x in v.split("|")]
        if not can_nhac_lan(lan):
            continue
        nut = refs[-1] if chieu == 1 else refs[0]
        tc = tiep_can(dg, wid, nut)
        if tc is None or tc[1] < 15:
            continue
        lay_muc(nut, wid, *tc)["lan"] = lan
        so_lan += 1

    diem = sorted(muc.values(), key=lambda x: x["id"])
    dem = {}
    for x in diem:
        for c in x["cam"]:
            k = c["loai"] + (" (theo giờ)" if c["gio"] else "")
            dem[k] = dem.get(k, 0) + 1
    noi_dung = json.dumps({
        "phien_ban": phien_ban,
        "cap_nhat_luc": luc_chay,
        "khu_vuc": ma_khu_vuc,
        "giai_thich": {
            "duong": "đoạn đường dẫn vào ngã tư theo chiều xe chạy, encoded polyline 5 chữ số; điểm cuối là ngã tư",
            "dai": "chiều dài đoạn dẫn vào (mét)",
            "cam.loai": "no_left_turn cấm rẽ trái, no_right_turn cấm rẽ phải, no_u_turn cấm quay đầu, "
                        "no_straight_on cấm đi thẳng, only_* chỉ được đi hướng đó",
            "cam.gio": "null là cấm cả ngày; có thì [bit ngày (bit 0 = thứ Hai), phút bắt đầu, phút kết thúc] giờ Việt Nam",
            "lan": "mũi tên từng làn từ trái sang phải theo thẻ turn:lanes (left, through, right, reverse = quay đầu)",
        },
        "giay_phep": "Dữ liệu © những người đóng góp OpenStreetMap, giấy phép ODbL",
        "diem": diem,
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tep = Path(tep)
    tep.parent.mkdir(parents=True, exist_ok=True)
    tep.write_bytes(noi_dung)
    thong_ke = {"so_diem": len(diem), "so_bien": sum(dem.values()), "theo_loai": dem,
                "so_lan": so_lan, "bo_qua": bo_qua, "kich_thuoc": len(noi_dung)}
    return hashlib.sha256(noi_dung).hexdigest(), thong_ke
