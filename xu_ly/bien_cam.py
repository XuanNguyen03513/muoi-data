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

import datetime
import hashlib
import json
import math
import re
import unicodedata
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
# Đường nội bộ: phần lớn là ngõ có tên (Ngõ 68 Phố Quan Nhân...), nhiều biển cấm rẽ đặt ở đầu ngõ.
NOI_BO = "service"
NOI_BO_BO_QUA = {"parking_aisle", "drive-through", "emergency_access"}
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
        # Thiếu nút ngã tư (via) thì tìm chỗ đường "từ" và đường "tới" gặp nhau.
        if len(tu) != 1 or not toi:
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
        self.noi_bo = set()    # id các đường nội bộ (ngõ)

    def way(self, w):
        hw = w.tags.get("highway")
        if hw not in XE_CHAY:
            if hw != NOI_BO or w.tags.get("service") in NOI_BO_BO_QUA or w.tags.get("access") in ("no", "private"):
                return
            self.noi_bo.add(w.id)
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


def tiep_can(dg, wid, nut, can_m=DO_DAI_TIEP_CAN_M, bat_dau=None):
    """Đoạn đường dẫn vào nut dọc wid, nối dài ngược lại bằng đường liền mạch cho đủ can_m mét.
    bat_dau: (dãy nút, dãy tọa độ) đã cắt sẵn khi nut nằm giữa đường wid.
    Trả về (dãy tọa độ theo chiều xe chạy, chiều dài) hoặc None."""
    kq = bat_dau or _chuoi_den(dg, wid, nut)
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
            if cid in dg.noi_bo and cur not in dg.noi_bo:
                diem += 15     # đường chính thì ưu tiên nối với đường chính, không nối vào ngõ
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


# ---------------------------------------------------------------- sổ biển bổ sung

HUONG_CHU = {
    "bac": 0, "dong bac": 45, "dong": 90, "dong nam": 135,
    "nam": 180, "tay nam": 225, "tay": 270, "tay bac": 315,
}
BAN_KINH_TIM_M = 40.0      # tìm ngã tư trong vòng 40 m quanh tọa độ ghi trong sổ
LECH_HUONG_SO = 45.0       # hướng xe đi ghi trong sổ được lệch tối đa 45 độ


def bo_dau(chu):
    """'Phố Thái Hà' -> 'pho thai ha' để so tên đường không phụ thuộc dấu và chữ hoa."""
    chu = unicodedata.normalize("NFD", (chu or "").replace("đ", "d").replace("Đ", "D"))
    chu = "".join(c for c in chu if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"\s+", " ", chu).strip()


def doc_huong(x):
    """Hướng xe đang đi: số độ (0 = Bắc, 90 = Đông) hoặc chữ 'Bắc', 'Đông Nam'... Không có: None."""
    if x is None or x == "":
        return None
    if isinstance(x, (int, float)):
        return float(x) % 360
    x = bo_dau(str(x)).replace("huong", "").replace("ve", "").replace("di", "").strip()
    try:
        return float(x) % 360
    except ValueError:
        return HUONG_CHU.get(x)


def _ngay_vn():
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=7)).date().isoformat()


def doc_so_bo_sung(tep, ma_khu_vuc):
    """Đọc nguon/bien_cam_bo_sung.json. Trả về (các biển còn hiệu lực của khu vực, các biển OSM cần bỏ, thống kê)."""
    tk = {"doc": 0, "het_han": 0, "chua_hieu_luc": 0, "sai_cach_ghi": []}
    if not tep or not Path(tep).exists():
        return [], {}, tk
    so = json.loads(Path(tep).read_text(encoding="utf-8"))
    hom_nay = _ngay_vn()
    ds = []
    for b in so.get("bien", []):
        if b.get("khu_vuc") != ma_khu_vuc:
            continue
        tk["doc"] += 1
        ma = b.get("ma") or "?"
        if b.get("het_han") and b["het_han"] < hom_nay:
            tk["het_han"] += 1
            continue
        if b.get("tu_ngay") and b["tu_ngay"] > hom_nay:
            tk["chua_hieu_luc"] += 1
            continue
        loai = b.get("loai")
        huong = doc_huong(b.get("huong"))
        gio = None
        if b.get("gio"):
            gio = doc_gio(b["gio"])
            if not gio:      # ghi giờ mà không đọc được thì bỏ, KHÔNG coi là cấm cả ngày
                tk["sai_cach_ghi"].append(f"{ma}: không đọc được giờ '{b['gio']}'")
                continue
        if loai not in CAM or "lat" not in b or "lon" not in b or (huong is None and not b.get("tu_duong")):
            tk["sai_cach_ghi"].append(f"{ma}: thiếu loại biển, tọa độ hoặc hướng đi/tên đường đi tới")
            continue
        ds.append({**b, "_huong": huong, "_gio": gio})
    bo = {}
    for x in so.get("bo_osm", []):
        if x.get("khu_vuc") in (None, "", ma_khu_vuc) and x.get("osm"):
            bo[str(x["osm"]).lstrip("r")] = x.get("ly_do", "")
    return ds, bo, tk


def _huong_cuoi(toa, m=20.0):
    """Hướng đi ở khoảng 20 m cuối của dãy tọa độ (để không bị lệch vì nút sát nhau)."""
    d, i = 0.0, len(toa) - 1
    while i > 0 and d < m:
        d += _dai(toa[i - 1], toa[i])
        i -= 1
    return _huong(toa[i], toa[-1])


def dat_bien_bo_sung(dg, cac_diem):
    """Tìm ngã tư và đoạn dẫn vào cho từng điểm trong sổ (lat, lon, _huong, tu_duong).
    Trả về danh sách cùng thứ tự: (nut, wid, (dãy nút, dãy tọa độ)) hoặc chuỗi lý do không đặt được.
    Không đoán: nếu có hai đoạn dẫn vào cùng khớp thì không đặt."""
    o = 0.002
    luoi = {}
    for k, p in enumerate(cac_diem):
        cy, cx = round(p["lat"] / o), round(p["lon"] / o)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                luoi.setdefault((cy + dy, cx + dx), []).append(k)
    gan = [[] for _ in cac_diem]      # (khoảng cách, nút, đường, vị trí nút trong đường)
    for wid, (refs, toa, _, _) in dg.duong.items():
        for i, (la, lo) in enumerate(toa):
            ks = luoi.get((round(la / o), round(lo / o)))
            if not ks:
                continue
            for k in ks:
                d = _dai((la, lo), (cac_diem[k]["lat"], cac_diem[k]["lon"]))
                if d <= BAN_KINH_TIM_M:
                    gan[k].append((d, refs[i], wid, i))
    kq = []
    for k, p in enumerate(cac_diem):
        if not gan[k]:
            kq.append("không có đường ô tô nào trong vòng 40 m")
            continue
        # Ngã tư: nút có từ hai đường khác tên trở lên gặp nhau; ưu tiên nút như vậy, rồi tới nút gần nhất.
        theo_nut = {}
        for d, nut, wid, i in gan[k]:
            theo_nut.setdefault(nut, [d, []])[1].append((wid, i))
        def diem_nut(nut):
            d, ds = theo_nut[nut]
            ten = {dg.duong[w][3] for w, _ in ds}
            la_nga_tu = len(ds) >= 3 or (len(ds) >= 2 and len(ten) >= 2)
            return d - (25 if la_nga_tu else 0)
        ten_tu = bo_dau(p.get("tu_duong"))
        ung_vien = []
        for nut in sorted(theo_nut, key=diem_nut)[:3]:
            for wid, i in theo_nut[nut][1]:
                refs, toa, mc, ten = dg.duong[wid]
                phan = []
                if i > 0 and mc != -1:
                    phan.append((list(refs[:i + 1]), list(toa[:i + 1])))
                if i < len(refs) - 1 and mc != 1:
                    phan.append((list(reversed(refs[i:])), list(reversed(toa[i:]))))
                for r2, t2 in phan:
                    lech = _lech(_huong_cuoi(t2), p["_huong"]) if p["_huong"] is not None else 0.0
                    if lech > LECH_HUONG_SO:
                        continue
                    if ten_tu and not (ten_tu in bo_dau(ten) or (bo_dau(ten) and bo_dau(ten) in ten_tu)):
                        continue
                    ung_vien.append((diem_nut(nut) + lech / 3, nut, wid, (r2, t2)))
            if ung_vien:
                break
        if not ung_vien:
            kq.append("không thấy đoạn đường nào đi tới ngã tư theo đúng hướng/tên đã ghi")
            continue
        ung_vien.sort(key=lambda x: x[0])
        khac = (ung_vien[1][2], ung_vien[1][3][0][0]) != (ung_vien[0][2], ung_vien[0][3][0][0]) if len(ung_vien) > 1 else False
        if khac and ung_vien[1][0] - ung_vien[0][0] < 5:
            kq.append("có hai đoạn đường cùng khớp, cần ghi rõ hơn hướng đi hoặc tên đường")
            continue
        kq.append(ung_vien[0][1:])
    return kq


# ---------------------------------------------------------------- xuất gói

def xuat_bien_cam(pbf, tep, phien_ban, luc_chay, ma_khu_vuc, don_gian_hoa, ma_hoa_polyline, tep_bo_sung=None):
    """Đọc file OSM của một khu vực và sổ biển bổ sung, ghi du_lieu/<ma>/bien_cam.json. Trả về (sha256, thống kê)."""
    qh = DocQuanHe()
    qh.apply_file(str(pbf))
    dg = DocDuong()
    dg.apply_file(str(pbf), locations=True, idx="flex_mem")

    muc = {}
    bo_qua = {"quan_he_thieu_thanh_phan": qh.loi, "khong_thay_duong": 0, "nga_tu_giua_duong": 0, "qua_ngan": 0}

    da_xu_ly = []      # (nút, đường, mã điểm) của biển OSM đã đặt, để tự kiểm tra cách đặt biển bổ sung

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
            gap = q["qua_w"] or [q["toi"]]
            for e in (fr[-1], fr[0]):
                if any(v in dg.duong and e in dg.duong[v][0] for v in gap):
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
        da_xu_ly.append((nut, q["tu"], m["id"]))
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

    # ---- Sổ biển bổ sung (nguon/bien_cam_bo_sung.json): biển chủ dự án báo, kèm nguồn ----
    ds_so, bo_osm, tk_so = doc_so_bo_sung(tep_bo_sung, ma_khu_vuc)
    tk_so["dat_duoc"], tk_so["khong_dat_duoc"], tk_so["bo_osm"] = 0, [], 0
    for b, kq in zip(ds_so, dat_bien_bo_sung(dg, ds_so)):
        if isinstance(kq, str):
            tk_so["khong_dat_duoc"].append(f"{b.get('ma')}: {kq}")
            continue
        nut, wid, bat_dau = kq
        tc = tiep_can(dg, wid, nut, bat_dau=bat_dau)
        if tc is None or tc[1] < 15:
            tk_so["khong_dat_duoc"].append(f"{b.get('ma')}: đoạn dẫn vào quá ngắn")
            continue
        m = lay_muc(nut, wid, *tc)
        tk_so["dat_duoc"] += 1
        if any(c["loai"] == b["loai"] and c["gio"] == b["_gio"] for c in m["cam"]):
            continue          # bản đồ đã có đúng biển này rồi
        m["cam"].append({"loai": b["loai"], "gio": b["_gio"], "vao": b.get("vao", ""),
                         "nguon": f"bo_sung {b.get('ma')}: {b.get('nguon', '')}",
                         "tin_cay": b.get("tin_cay", "vua"), "ngay": b.get("ngay_ghi", "")})
    # Biển trên bản đồ mà chủ dự án báo là không còn / sai: bỏ đi.
    if bo_osm:
        for m in muc.values():
            truoc = len(m["cam"])
            m["cam"] = [c for c in m["cam"] if not (c["nguon"].startswith("osm r") and c["nguon"][5:] in bo_osm)]
            tk_so["bo_osm"] += truoc - len(m["cam"])
        for k in [k for k, m in muc.items() if not m["cam"] and not m["lan"]]:
            del muc[k]

    # ---- Tự kiểm tra cách đặt biển bổ sung: lấy 40 biển OSM đã biết chỗ, giả làm biển ghi trong sổ
    # (tọa độ lệch 10 m, chỉ ghi hướng đi) rồi xem có đặt đúng ngã tư và đúng đoạn dẫn vào không.
    mau = da_xu_ly[:: max(1, len(da_xu_ly) // 40)][:40]
    gia = []
    for nut, wid, ma in mau:
        toa = tiep_can(dg, wid, nut)[0]
        la, lo = toa[-1]
        gia.append({"lat": la + 10 / 110540.0, "lon": lo, "_huong": _huong_cuoi(toa), "tu_duong": ""})
    dung = sum(1 for (nut, wid, ma), kq in zip(mau, dat_bien_bo_sung(dg, gia))
               if not isinstance(kq, str) and f"{kq[0]}-{kq[1]}" == ma)
    tk_so["tu_kiem_tra"] = f"{dung}/{len(mau)}"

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
                "so_lan": so_lan, "bo_qua": bo_qua, "so_bo_sung": tk_so, "kich_thuoc": len(noi_dung)}
    return hashlib.sha256(noi_dung).hexdigest(), thong_ke
