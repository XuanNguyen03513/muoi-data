#!/usr/bin/env python3
"""Bộ xử lý dữ liệu hằng ngày của Muối.

Việc làm:
1. Cắt file OpenStreetMap Việt Nam theo ranh giới từng khu vực (cau_hinh/khu_vuc.json).
2. Lấy camera tốc độ, camera đèn đỏ, camera giám sát giao thông.
3. Gộp các điểm cách nhau dưới 30 m cùng hướng, chấm mức tin cậy.
4. Xuất gói dữ liệu theo tỉnh (du_lieu/<ma>/camera.json) và mục lục có số phiên bản.
5. Xuất gói giới hạn tốc độ theo đoạn đường (du_lieu/<ma>/toc_do.json.gz) cho app.
6. Xuất biển cấm rẽ, cấm quay đầu và mũi tên làn (du_lieu/<ma>/bien_cam.json), xem bien_cam.py.
7. Xuất trạm xăng, trạm sạc, trạm dừng nghỉ (tram.json) và đoạn cấm vượt, cấm ô tô (doan_cam.json), xem tram_duong.py.

Chạy:  python xu_ly/cap_nhat.py --pbf tam/vietnam.osm.pbf
Cần:   công cụ "osmium" (gói osmium-tool) và thư viện Python "osmium".
Nếu có bước nào lỗi, chương trình dừng và không ghi đè gói cũ.
"""

import argparse
import csv
import datetime as dt
import gzip
import hashlib
import json
import math
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

import osmium

from bien_cam import xuat_bien_cam
from tram_duong import xuat_tram_duong

GOC = Path(__file__).resolve().parent.parent
KHOANG_GOP_M = 30          # gộp điểm cách nhau dưới 30 m
LECH_HUONG_TOI_DA = 45     # coi là cùng hướng nếu lệch dưới 45 độ

DUONG_CHINH = ["motorway", "trunk", "primary", "secondary", "tertiary"]
DUONG_PHU = ["unclassified", "residential", "living_street"]
TEN_DUONG = {
    "motorway": "Cao tốc",
    "trunk": "Quốc lộ chính",
    "primary": "Đường cấp 1",
    "secondary": "Đường cấp 2",
    "tertiary": "Đường cấp 3",
    "unclassified": "Đường nhỏ",
    "residential": "Đường khu dân cư",
    "living_street": "Ngõ, phố ưu tiên đi bộ",
}
UU_TIEN_LOAI = {"toc_do": 0, "den_do": 1, "giam_sat": 2, "di_dong": 3}
HUONG_CHU = {
    "N": 0, "NNE": 22.5, "NE": 45, "ENE": 67.5, "E": 90, "ESE": 112.5,
    "SE": 135, "SSE": 157.5, "S": 180, "SSW": 202.5, "SW": 225, "WSW": 247.5,
    "W": 270, "WNW": 292.5, "NW": 315, "NNW": 337.5,
}
NGUON_CHINH_THUC = {"cong_an", "co_quan_nha_nuoc", "chu_du_an"}
NGUON_PHU = {"kiemtraphatnguoi", "dien_dan"}   # trang tổng hợp, diễn đàn: chưa kiểm chứng

# Gói giới hạn tốc độ: loại đường được mã hóa bằng số thứ tự trong danh sách này.
XE_CHAY = DUONG_CHINH + DUONG_PHU
MA_LOAI = {k: i for i, k in enumerate(XE_CHAY)}
SAI_SO_DON_GIAN_M = 4.0      # bỏ bớt điểm trên đường thẳng, giữ đường lệch không quá 4 m
MAT_DO_KHU_DAN_CU = 6000.0   # trung bình mét đường khu dân cư mỗi ô lưới (~1 km²) để coi là khu dân cư


# ---------------------------------------------------------------- tiện ích

def chay(*lenh):
    lenh = [str(x) for x in lenh]
    print("$", " ".join(lenh), flush=True)
    subprocess.run(lenh, check=True)


def doc_json(duong_dan, mac_dinh=None):
    try:
        return json.loads(Path(duong_dan).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return mac_dinh


def ghi_json(duong_dan, du_lieu):
    duong_dan = Path(duong_dan)
    duong_dan.parent.mkdir(parents=True, exist_ok=True)
    noi_dung = json.dumps(du_lieu, ensure_ascii=False, indent=1) + "\n"
    duong_dan.write_text(noi_dung, encoding="utf-8")
    return hashlib.sha256(noi_dung.encode("utf-8")).hexdigest()


def khoang_cach_m(a, b):
    r = 6371000.0
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dp = p2 - p1
    dl = math.radians(b["lon"] - a["lon"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def doc_huong(gia_tri):
    """Đổi thẻ direction của OSM thành độ (0 = Bắc, 90 = Đông). Không rõ thì None."""
    if not gia_tri:
        return None
    v = gia_tri.strip().upper().split(";")[0]
    if v in HUONG_CHU:
        return HUONG_CHU[v]
    try:
        return float(v) % 360
    except ValueError:
        return None   # ví dụ "forward", "backward": cần đối chiếu đường, để chủ dự án bổ sung


def doc_toc_do(gia_tri):
    """Đổi thẻ maxspeed thành km/h. Giá trị kiểu 'VN:urban' trả về None."""
    if not gia_tri:
        return None
    v = gia_tri.strip().lower().split(";")[0]
    try:
        if v.endswith("mph"):
            return round(float(v[:-3]) * 1.609)
        return int(float(v.replace("km/h", "").strip()))
    except ValueError:
        return None


def don_gian_hoa(diem, sai_so_m=SAI_SO_DON_GIAN_M):
    """Bỏ bớt điểm thừa trên đường (thuật toán Douglas-Peucker) để gói nhỏ hơn."""
    if len(diem) < 3:
        return diem
    kx = 111320.0 * math.cos(math.radians(diem[0][0]))
    ky = 110540.0
    xy = [(p[1] * kx, p[0] * ky) for p in diem]
    giu = [False] * len(diem)
    giu[0] = giu[-1] = True
    viec = [(0, len(diem) - 1)]
    while viec:
        a, b = viec.pop()
        ax, ay = xy[a]
        dx, dy = xy[b][0] - ax, xy[b][1] - ay
        l2 = dx * dx + dy * dy
        xa_nhat, i_xa = -1.0, -1
        for i in range(a + 1, b):
            px, py = xy[i][0] - ax, xy[i][1] - ay
            t = 0.0 if l2 == 0 else max(0.0, min(1.0, (px * dx + py * dy) / l2))
            d = math.hypot(px - t * dx, py - t * dy)
            if d > xa_nhat:
                xa_nhat, i_xa = d, i
        if xa_nhat > sai_so_m:
            giu[i_xa] = True
            viec += [(a, i_xa), (i_xa, b)]
    return [p for p, g in zip(diem, giu) if g]


def ma_hoa_polyline(diem):
    """Mã hóa dãy tọa độ thành chuỗi ngắn (kiểu "encoded polyline", độ chính xác 5 chữ số thập phân)."""
    kq, truoc_lat, truoc_lon = [], 0, 0
    for lat, lon in diem:
        ilat, ilon = round(lat * 1e5), round(lon * 1e5)
        for v in (ilat - truoc_lat, ilon - truoc_lon):
            v = ~(v << 1) if v < 0 else v << 1
            while v >= 0x20:
                kq.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            kq.append(chr(v + 63))
        truoc_lat, truoc_lon = ilat, ilon
    return "".join(kq)


def toc_do_uoc_tinh(loai, mot_chieu, khu_dan_cu):
    """Tốc độ tối đa của ô tô con khi bản đồ không ghi, theo Thông tư 38/2024/TT-BGTVT.

    Trong khu đông dân cư: đường đôi hoặc một chiều 60, đường hai chiều 50.
    Ngoài khu đông dân cư: đường đôi hoặc một chiều 90, đường hai chiều 80.
    Cao tốc không ghi biển: lấy 90 cho chắc. "Đường đôi" đoán theo thẻ một chiều của OSM.
    """
    if loai == "motorway":
        return 90
    doi = mot_chieu and loai in DUONG_CHINH
    if khu_dan_cu:
        return 60 if doi else 50
    return 90 if doi else 80


def xuat_toc_do(doc, tep, phien_ban, luc_chay):
    """Ghi gói giới hạn tốc độ của một khu vực, nén gzip. Trả về (sha256, số đoạn, số byte)."""
    def mat_do(lat, lon):
        o = (int(lat * 100), int(lon * 100))
        return sum(doc.mat_do.get((o[0] + i, o[1] + j), 0.0) for i in (-1, 0, 1) for j in (-1, 0, 1)) / 9

    doan = []
    for ma, gioi_han, mot_chieu, nhanh, toa in doc.duong:
        giua = toa[len(toa) // 2]
        kdc = mat_do(*giua) > MAT_DO_KHU_DAN_CU
        co = (1 if mot_chieu else 0) | (2 if kdc else 0) | (4 if nhanh else 0)
        doan.append([ma, gioi_han, co, toc_do_uoc_tinh(XE_CHAY[ma], mot_chieu, kdc), ma_hoa_polyline(toa)])
    noi_dung = json.dumps({
        "phien_ban": phien_ban,
        "cap_nhat_luc": luc_chay,
        "loai_duong": XE_CHAY,
        "cot": ["loai_duong", "gioi_han_ban_do", "co", "uoc_tinh", "toa_do"],
        "giai_thich": {
            "gioi_han_ban_do": "km/h theo thẻ maxspeed của OSM; 0 là bản đồ không ghi",
            "co": "cộng các số: 1 một chiều, 2 đoán là khu đông dân cư, 4 đường nhánh nối",
            "uoc_tinh": "km/h dùng khi bản đồ không ghi (Thông tư 38/2024/TT-BGTVT), báo là 'ước tính'",
            "toa_do": "encoded polyline, 5 chữ số thập phân",
        },
        "giay_phep": "Dữ liệu © những người đóng góp OpenStreetMap, giấy phép ODbL",
        "doan": doan,
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tep = Path(tep)
    tep.parent.mkdir(parents=True, exist_ok=True)
    nen = gzip.compress(noi_dung, compresslevel=9, mtime=0)
    tep.write_bytes(nen)
    return hashlib.sha256(nen).hexdigest(), len(doan), len(nen)


def cung_huong(a, b):
    if a["huong"] is None or b["huong"] is None:
        return True
    lech = abs(a["huong"] - b["huong"]) % 360
    return min(lech, 360 - lech) < LECH_HUONG_TOI_DA


def ngay_du_lieu_osm(pbf):
    try:
        dau = osmium.io.Reader(str(pbf), osmium.osm.osm_entity_bits.NOTHING)
        gia_tri = dau.header().get("osmosis_replication_timestamp")
        dau.close()
        return gia_tri or None
    except Exception:  # không quan trọng, thiếu thì bỏ qua
        return None


# ---------------------------------------------------------------- đọc OSM

class DocQuanHeCuongChe(osmium.SimpleHandler):
    """Lượt 1: tìm quan hệ type=enforcement (cách gắn thẻ thứ hai của camera tốc độ)."""

    def __init__(self):
        super().__init__()
        self.danh_sach = []
        self.can_nut = set()

    def relation(self, r):
        if r.tags.get("type") != "enforcement":
            return
        thiet_bi = [m.ref for m in r.members if m.type == "n" and m.role == "device"]
        if not thiet_bi:
            return
        self.danh_sach.append({"id": r.id, "the": {t.k: t.v for t in r.tags}, "thiet_bi": thiet_bi})
        self.can_nut.update(thiet_bi)


class DocChinh(osmium.SimpleHandler):
    """Lượt 2: camera dạng điểm, tọa độ thiết bị của quan hệ, và độ phủ giới hạn tốc độ."""

    def __init__(self, can_nut, can_ten=frozenset()):
        super().__init__()
        self.can_nut = can_nut
        self.can_ten = can_ten          # tên đường (đã chuẩn hóa) cần tìm nút giao
        self.nut_theo_ten = {}          # tên -> {số hiệu nút: (lat, lon)}
        self.khung = [90.0, 180.0, -90.0, -180.0]   # khung bao của khu vực
        self.hinh = {}                  # tên đường / cao tốc (đã chuẩn hóa) -> các đoạn [(lat, lon), ...]
        self.cao_toc = {}               # tên cao tốc (đã chuẩn hóa) -> các số hiệu trên bản đồ
        self.duong = []                 # đoạn đường cho gói giới hạn tốc độ
        self.mat_do = {}                # ô lưới 0,01 độ -> mét đường khu dân cư
        self.toa_do = {}
        self.diem = []
        self.thong_ke = {k: {"m": 0.0, "m_co_toc_do": 0.0} for k in DUONG_CHINH + DUONG_PHU}

    def node(self, n):
        if not n.location.valid():
            return
        lat, lon = n.location.lat, n.location.lon
        k = self.khung
        if lat < k[0]: k[0] = lat
        if lon < k[1]: k[1] = lon
        if lat > k[2]: k[2] = lat
        if lon > k[3]: k[3] = lon
        if n.id in self.can_nut:
            self.toa_do[n.id] = (n.location.lat, n.location.lon)
        t = n.tags
        loai = None
        if t.get("highway") == "speed_camera":
            loai = "toc_do"
        elif t.get("man_made") == "surveillance" and (
            t.get("surveillance") == "traffic" or t.get("surveillance:zone") == "traffic"
        ):
            loai = "giam_sat"
        if loai:
            self.diem.append({
                "nguon_ten": "osm",
                "ma": f"n{n.id}",
                "lat": n.location.lat,
                "lon": n.location.lon,
                "loai": loai,
                "huong": doc_huong(t.get("direction") or t.get("camera:direction")),
                "gioi_han": doc_toc_do(t.get("maxspeed")),
            })

    def way(self, w):
        hw = w.tags.get("highway")
        if not hw:
            return
        if self.can_ten:
            ten = {chuan_hoa_ten(x) for k in ("name", "alt_name", "old_name", "ref")
                   for x in (w.tags.get(k) or "").split(";") if x.strip()}
            for t in ten & self.can_ten:
                nut = self.nut_theo_ten.setdefault(t, {})
                for nd in w.nodes:
                    if nd.location.valid():
                        nut[nd.ref] = (nd.location.lat, nd.location.lon)
                # "Đường/phố Thăng Long" chuẩn hóa ra cùng mã với "Đại lộ Thăng Long": chỉ lấy đại lộ.
                if t == "thanglong" and not any(
                        "dai lo" in bo_dau(w.tags.get(k) or "") for k in ("name", "alt_name", "old_name")):
                    continue
                if la_tuyen_lon(t) and hw in DUONG_CHINH + DUONG_PHU:
                    self.hinh.setdefault(t, []).append(
                        [(nd.location.lat, nd.location.lon) for nd in w.nodes if nd.location.valid()])
        if hw in ("motorway", "trunk"):
            ten_ct = chuan_hoa_ten(w.tags.get("name") or "")
            if ten_ct.startswith("caotoc"):
                self.cao_toc.setdefault(ten_ct, set()).update(
                    x.strip() for x in (w.tags.get("ref") or "").split(";") if x.strip())
                self.hinh.setdefault(ten_ct, []).append(
                    [(nd.location.lat, nd.location.lon) for nd in w.nodes if nd.location.valid()])
        loai = hw[:-5] if hw.endswith("_link") else hw
        if loai not in self.thong_ke:
            return
        try:
            dai = osmium.geom.haversine_distance(w.nodes)
        except osmium.InvalidLocationError:
            return
        toa = [(n.location.lat, n.location.lon) for n in w.nodes]
        gh = [doc_toc_do(w.tags.get(k)) for k in ("maxspeed", "maxspeed:forward", "maxspeed:backward")]
        gh = [x for x in gh if x]
        mot_chieu = (w.tags.get("oneway") in ("yes", "1", "-1") or loai == "motorway"
                     or w.tags.get("junction") == "roundabout")
        self.duong.append((MA_LOAI[loai], min(gh) if gh else 0, mot_chieu, hw.endswith("_link"),
                           don_gian_hoa(toa)))
        if loai in ("residential", "living_street"):
            o = (int(toa[0][0] * 100), int(toa[0][1] * 100))
            self.mat_do[o] = self.mat_do.get(o, 0.0) + dai
        self.thong_ke[loai]["m"] += dai
        if "maxspeed" in w.tags or "maxspeed:forward" in w.tags or "maxspeed:backward" in w.tags:
            self.thong_ke[loai]["m_co_toc_do"] += dai


def lay_camera_osm(pbf, can_ten=frozenset()):
    l1 = DocQuanHeCuongChe()
    l1.apply_file(str(pbf))
    l2 = DocChinh(l1.can_nut, can_ten)
    l2.apply_file(str(pbf), locations=True, idx="flex_mem")

    diem = list(l2.diem)
    for qh in l1.danh_sach:
        the = qh["the"]
        cuong_che = the.get("enforcement", "")
        loai = {"maxspeed": "toc_do", "average_speed": "toc_do",
                "traffic_signals": "den_do"}.get(cuong_che, "giam_sat")
        for nut in qh["thiet_bi"]:
            if nut not in l2.toa_do:
                continue
            lat, lon = l2.toa_do[nut]
            diem.append({
                "nguon_ten": "osm",
                "ma": f"r{qh['id']}",
                "lat": lat, "lon": lon, "loai": loai,
                "huong": doc_huong(the.get("direction")),
                "gioi_han": doc_toc_do(the.get("maxspeed")),
            })
    return diem, l2


# ---------------------------------------------------------------- gộp, chấm tin cậy

def cham_tin_cay(cam):
    """Cao: nguồn chính thức, hoặc hai nguồn độc lập (ít nhất một nguồn không phải trang tổng hợp).
    Vừa: một nguồn, hoặc hai trang tổng hợp khác nhau cùng ghi. Thấp: một trang tổng hợp, chưa kiểm chứng."""
    nguon = {n["ten"] for n in cam["nguon"]}
    if nguon & NGUON_CHINH_THUC:
        return "cao"
    if len(nguon) >= 2:
        return "cao" if nguon - NGUON_PHU else "vua"
    if nguon <= NGUON_PHU:
        return "thap"
    if cam["loai"] == "giam_sat" and nguon == {"osm"}:
        return "thap"   # camera giám sát trên OSM chưa chắc là camera phạt nguội
    return "vua"


def gop_va_xuat(diem, cu, hom_nay):
    """Gộp điểm cách nhau dưới 30 m cùng hướng, giữ ngày thấy đầu tiên từ gói cũ."""
    ngay_dau_cu = {c["id"]: c.get("ngay_thay_dau", hom_nay) for c in (cu or [])}
    diem = sorted(diem, key=lambda d: (d["nguon_ten"] != "osm", UU_TIEN_LOAI[d["loai"]], d["ma"]))
    ket_qua = []
    for d in diem:
        d = dict(d, lat=round(d["lat"], 6), lon=round(d["lon"], 6))
        nguon = {"ten": d["nguon_ten"], "ma": d["ma"], "ngay_thay_cuoi": hom_nay}
        if d.get("ghi_chu"):
            nguon["ghi_chu"] = d["ghi_chu"]
        trung = next((k for k in ket_qua
                      if khoang_cach_m(k, d) < KHOANG_GOP_M and cung_huong(k, d)), None)
        if trung:
            if (d["nguon_ten"], d["ma"]) not in {(n["ten"], n["ma"]) for n in trung["nguon"]}:
                trung["nguon"].append(nguon)
            if UU_TIEN_LOAI[d["loai"]] < UU_TIEN_LOAI[trung["loai"]]:
                trung["loai"] = d["loai"]
            trung["huong"] = trung["huong"] if trung["huong"] is not None else d["huong"]
            trung["gioi_han"] = trung["gioi_han"] or d["gioi_han"]
            continue
        ma = f"{d['nguon_ten']}-{d['ma']}"
        cam = {
            "id": ma,
            "lat": d["lat"],
            "lon": d["lon"],
            "huong": d["huong"],
            "loai": d["loai"],
            "gioi_han": d["gioi_han"],
            "nguon": [nguon],
            "ngay_thay_dau": ngay_dau_cu.get(ma, hom_nay),
            "ngay_thay_cuoi": hom_nay,
            "trang_thai": "hoat_dong",
        }
        if d.get("vi_tri"):
            cam["vi_tri"] = d["vi_tri"]
        ket_qua.append(cam)
    for c in ket_qua:
        c["tin_cay"] = cham_tin_cay(c)
    return ket_qua


# ---------------------------------------------------------------- nguồn phụ (trang tổng hợp, diễn đàn)

def chuan_hoa_ten(ten):
    """'Phố Hoàng Đạo Thuý' -> 'hoang dao thuy' để so tên đường bất kể dấu và chữ 'đường/phố'."""
    s = unicodedata.normalize("NFD", ten.replace("đ", "d").replace("Đ", "D"))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s).strip()
    s = re.sub(r"^quoc lo\s*", "ql ", s)
    while True:   # bỏ hết chữ "đường", "phố", "đại lộ" ở đầu (không bỏ "ngõ": sẽ nhầm với "Ngô")
        moi = re.sub(r"^(duong|pho|dai lo)\s+", "", s)
        if moi == s:
            break
        s = moi
    s = re.sub(r"\s+", "", s)   # bỏ khoảng trắng: "Yec Xanh" và "Yecxanh" là một
    return re.sub(r"^(dt|tl|dh)(\d)", r"\2", s)   # "ĐT.419" và "Đường 419" là một


def doc_nguon_phu(ma_khu_vuc):
    """Đọc các bảng trong thư mục nguon/ (mỗi bảng một nguồn), lấy dòng của khu vực này."""
    dong = []
    for tep in sorted((GOC / "nguon").glob("*.csv")):
        with tep.open(encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                if r.get("khu_vuc") == ma_khu_vuc:
                    r["_nguon"] = r.get("nguon") or tep.stem
                    dong.append(r)
    return dong


def tim_nut_giao(nut_theo_ten, a, b):
    na = nut_theo_ten.get(chuan_hoa_ten(a))
    nb = nut_theo_ten.get(chuan_hoa_ten(b))
    if not chuan_hoa_ten(a) or not chuan_hoa_ten(b) or not na or not nb:
        return None, "không thấy tên đường trên bản đồ"
    chung = set(na) & set(nb)
    if not chung:
        return None, "hai đường không cắt nhau trên bản đồ"
    diem = [na[i] for i in chung]
    tam = {"lat": sum(p[0] for p in diem) / len(diem), "lon": sum(p[1] for p in diem) / len(diem)}
    if max(khoang_cach_m(tam, {"lat": p[0], "lon": p[1]}) for p in diem) > 200:
        return None, "hai đường cắt nhau ở nhiều nơi, không biết chỗ nào"
    return (tam["lat"], tam["lon"]), None


def dinh_vi_nguon_phu(dong, doc):
    """Gán tọa độ cho từng dòng nguồn phụ. Trả về (các điểm, các dòng không định vị được)."""
    k = doc.khung
    diem, loi = [], []
    for r in dong:
        toa_do, ly_do = None, None
        if r.get("lat") and r.get("lon"):
            toa_do = (float(r["lat"]), float(r["lon"]))
            if not (k[0] - 0.02 <= toa_do[0] <= k[2] + 0.02 and k[1] - 0.02 <= toa_do[1] <= k[3] + 0.02):
                toa_do, ly_do = None, "tọa độ ghi trong địa chỉ nằm ngoài khu vực"
        elif r.get("duong_a") and r.get("duong_b"):
            toa_do, ly_do = tim_nut_giao(doc.nut_theo_ten, r["duong_a"], r["duong_b"])
        elif r.get("cach_dinh_vi") == "cay_so":
            ly_do = "ghi theo cây số, chưa định vị được"
        else:
            ly_do = "địa chỉ không đủ để định vị"
        if not toa_do:
            loi.append({"nguon": r["_nguon"], "dia_chi": r.get("dia_chi", ""), "ly_do": ly_do})
            continue
        diem.append({
            "nguon_ten": r["_nguon"],
            "ma": hashlib.sha1((r.get("dia_chi", "") + "|" + r.get("don_vi", "")).encode("utf-8")).hexdigest()[:10],
            "lat": toa_do[0], "lon": toa_do[1],
            "loai": r.get("loai") if r.get("loai") in UU_TIEN_LOAI else "giam_sat",
            "huong": None, "gioi_han": None,
            "vi_tri": "nut_giao" if r.get("duong_a") else "gps",
            "ghi_chu": r.get("dia_chi", "")[:200],
        })
    return diem, loi


# ---------------------------------------------------------------- tuyến có camera (điểm ghi theo cây số)
#
# Số km trong địa chỉ không đặt được thành tọa độ chính xác (thử trên QL32 lệch hơn 10 km),
# nên các điểm này không đưa lên bản đồ mà gom thành "tuyến có camera" để app nhắc theo tuyến.

def bo_dau(s):
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+\- ]+", " ", s)).strip()


# Đường có tên (không có số hiệu) nhưng dài và chỉ có một trong vùng: được xuất hình để app nhắc theo tuyến.
# Các phố khác thì không: tên phố trùng nhau giữa các thành phố, nhắc sẽ nhầm chỗ.
TEN_DEP = {"hochiminh": "Đường Hồ Chí Minh", "thanglong": "Đại lộ Thăng Long"}


def la_tuyen_lon(ma):
    return bool(re.fullmatch(r"ql\d+[a-z]?|\d{3}[a-z]?", ma)) or ma in TEN_DEP


def doc_tuyen(dia_chi):
    """'Km 147+200 đường Quốc lộ 2 ...' -> ('ql2', 'Quốc lộ 2', 147.2). Không rõ tuyến thì mã là None."""
    s = bo_dau(dia_chi)
    km = None
    m = re.search(r"km\s*(\d+)\s*(?:\+\s*(\d+))?", s)
    if m:
        km = int(m.group(1)) + (int(m.group(2)) / 1000 if m.group(2) else 0)
    ql = re.search(r"\b(?:quoc lo|ql)\s*(?:so\s*)?(\d+[a-z]?)\b", s)
    m = re.search(r"cao toc\s+([a-z0-9 \-]+)", s)
    if not ql and re.search(r"\b(?:dai lo thang long|lang\s*-?\s*hoa lac)\b", s):
        return "thanglong", TEN_DEP["thanglong"], km
    if ql and not (m and m.start() < ql.start()):
        so = re.sub(r"^(\d+)a$", r"\1", ql.group(1))   # QL1A, QL2A, QL6A là QL1, QL2, QL6 trên bản đồ
        return "ql" + so, "Quốc lộ " + so.upper(), km
    if m:
        dau = re.split(r"\b(?:huong|km|doan|tai|thuoc|dia ban)\b", m.group(1))[0]
        seg = [x.replace(" ", "") for x in dau.split("-") if x.strip()]
        goc = re.search(r"(?i)cao tốc\s+([^,(]+)", dia_chi)
        ten = "Cao tốc " + (goc.group(1).strip() if goc else dau.strip())
        return "ct:" + "".join(seg[:2]), re.split(r"(?i)\s+(?:hướng|km)\b", ten)[0], km
    m = re.search(r"\b(?:dt|tl|duong tinh|tinh lo)\s*(\d+[a-z]?)\b", s) or re.search(r"\bduong (\d{2,3}[a-z]?)\b", s)
    if m:
        return m.group(1), "Đường tỉnh " + m.group(1).upper(), km
    m = re.search(r"\b(?:duong|dai lo)\s+([a-z ]+?)\s*(?:[,(]|\bhuong\b|$)", s)
    if m:
        ten = re.split(r"\b(?:phuong|xa|thanh pho|tp|tinh|huyen|thi tran|tt|dia ban|doan|thuoc|qua)\b",
                       m.group(1))[0].strip()
        ma = chuan_hoa_ten(ten) if len(ten) >= 4 else ""
        return (ma, TEN_DEP.get(ma) or "Đường " + ten.title(), km) if ma else (None, None, km)
    return None, None, km


# Tên tỉnh, thành đứng một mình không đủ phân biệt cao tốc (nhiều tuyến cùng đi qua một tỉnh).
CHUNG_CHUNG = {"hanoi", "tphanoi", "ninhbinh", "namdinh", "hanam", "haiphong", "phutho", "tuyenquang",
               "hoabinh", "langson", "bacgiang", "thainguyen", "laocai", "thanhhoa", "quoclo45", "ql45"}


def doan_cao_toc(dia_chi):
    """Các đoạn trong tên cao tốc: 'Pháp Vân - Cầu Giẽ - Ninh Bình' -> {'phapvan', 'caugie', 'ninhbinh'}."""
    m = re.search(r"cao toc\s+([a-z0-9 \-]+)", bo_dau(dia_chi))
    if not m:
        return set()
    dau = re.split(r"\b(?:huong|km|doan|tai|thuoc|dia ban)\b", m.group(1))[0]
    viet_tat = {"cg": "caugie", "cb": "caobo", "ms": "maison", "nb": "ninhbinh", "pv": "phapvan"}
    doan = [viet_tat.get(x.replace(" ", ""), x.replace(" ", "")) for x in dau.split("-") if x.strip()]
    cap = {a + b for a, b in zip(doan, doan[1:]) if len(a) >= 4 and len(b) >= 4}   # hai đoạn liền nhau
    le = {x for x in doan if len(x) >= 5} - CHUNG_CHUNG
    return cap | le


def gop_cao_toc(ds):
    """Một cao tốc hay được ghi nhiều kiểu ('Pháp Vân - Cầu Giẽ', 'Pháp Vân - CG - CB'): cùng tên trên bản đồ thì là một."""
    def gop(cu, t):
        cu["so_vi_tri"] += t["so_vi_tri"]
        cu["km"] = sorted(set(cu["km"]) | set(t["km"]))
        for k, v in t["loai"].items():
            cu["loai"][k] = cu["loai"].get(k, 0) + v
        for k in ("nguon", "ref_osm", "ten_osm"):
            cu[k] = sorted(set(cu[k]) | set(t[k]))
        cu["tin_cay"] = cham_tin_cay({"nguon": [{"ten": n} for n in cu["nguon"]], "loai": "toc_do"})

    ra = []
    for t in ds:
        # Một mục mới có thể nối hai mục đang tách rời: gộp hết vào mục đầu.
        trung = [x for x in ra if x["ma"].startswith("ct:") and t["ma"].startswith("ct:")
                 and set(x["ten_osm"]) & set(t["ten_osm"])]
        if not trung:
            ra.append(t)
            continue
        gop(trung[0], t)
        for x in trung[1:]:
            gop(trung[0], x)
            ra.remove(x)
    return ra


def hinh_tuyen(t, doc):
    """Hình của tuyến trong khu vực (encoded polyline), để app biết xe đang đi trên tuyến. Lệch không quá 6 m."""
    ten = t.get("ten_osm", []) if t["ma"].startswith("ct:") else [t["ma"]]
    return [ma_hoa_polyline(don_gian_hoa(d, 6.0)) for k in ten for d in doc.hinh.get(k, []) if len(d) >= 2]


def gom_tuyen(dong, doc):
    """Gom các dòng ghi theo cây số thành tuyến. Trả về (các tuyến, số dòng không rõ tuyến)."""
    tuyen, khong_ro = {}, 0
    for r in dong:
        if r.get("cach_dinh_vi") != "cay_so":
            continue
        ma, ten, km = doc_tuyen(r.get("dia_chi", ""))
        if not ma:
            khong_ro += 1
            continue
        t = tuyen.setdefault(ma, {"ma": ma, "ten": ten, "so_vi_tri": 0, "km": set(),
                                  "loai": {}, "nguon": set()})
        t["so_vi_tri"] += 1
        if km is not None:
            t["km"].add(round(km, 1))
        loai = r.get("loai") if r.get("loai") in UU_TIEN_LOAI else "giam_sat"
        t["loai"][loai] = t["loai"].get(loai, 0) + 1
        t["nguon"].add(r["_nguon"])
        if ma.startswith("ct:"):
            t.setdefault("doan", set()).update(doan_cao_toc(r.get("dia_chi", "")))
    ket_qua = []
    for t in sorted(tuyen.values(), key=lambda x: -x["so_vi_tri"]):
        if t["ma"].startswith("ct:"):
            doan = t.pop("doan", set())
            ten_bd = [k for k in doc.cao_toc if any(x in k for x in doan)]
            t["ref_osm"] = sorted({x for k in ten_bd for x in doc.cao_toc[k]})
            t["ten_osm"] = sorted(ten_bd)
            t["tren_ban_do"] = bool(ten_bd)
        else:
            t["tren_ban_do"] = t["ma"] in doc.nut_theo_ten
        t["km"] = sorted(t["km"])
        t["nguon"] = sorted(t["nguon"])
        t["tin_cay"] = cham_tin_cay({"nguon": [{"ten": n} for n in t["nguon"]], "loai": "toc_do"})
        ket_qua.append(t)
    ket_qua = gop_cao_toc(ket_qua)
    for t in ket_qua:
        t["hinh"] = hinh_tuyen(t, doc)
    return ket_qua, khong_ro


# ---------------------------------------------------------------- báo cáo độ phủ

def bang_do_phu(thong_ke):
    dong = []
    tong = {"chinh": [0.0, 0.0], "tat_ca": [0.0, 0.0]}
    for loai in DUONG_CHINH + DUONG_PHU:
        m, co = thong_ke[loai]["m"], thong_ke[loai]["m_co_toc_do"]
        dong.append({"loai": loai, "ten": TEN_DUONG[loai], "km": round(m / 1000, 1),
                     "km_co_gioi_han": round(co / 1000, 1),
                     "phan_tram": round(100 * co / m, 1) if m else None})
        tong["tat_ca"][0] += m
        tong["tat_ca"][1] += co
        if loai in DUONG_CHINH:
            tong["chinh"][0] += m
            tong["chinh"][1] += co
    pt = {k: (round(100 * v[1] / v[0], 1) if v[0] else None) for k, v in tong.items()}
    return {"theo_loai": dong, "phan_tram_duong_chinh": pt["chinh"], "phan_tram_tat_ca": pt["tat_ca"]}


def viet_bao_cao(ket_qua_vung, ngay_osm, luc_chay):
    ghi_json(GOC / "bao_cao" / "do_phu_toc_do.json",
             {"cap_nhat_luc": luc_chay, "du_lieu_osm_ngay": ngay_osm, "khu_vuc": ket_qua_vung})
    dong = [
        "# Độ phủ giới hạn tốc độ trên OpenStreetMap",
        "",
        f"Lần chạy: {luc_chay}. Dữ liệu OSM tính đến: {ngay_osm or 'không rõ'}.",
        "",
        "\"Đường chính\" gồm cao tốc, quốc lộ và đường cấp 1 đến cấp 3. "
        "Đoạn nào thiếu giới hạn, app dùng mức mặc định theo loại đường và gắn nhãn \"ước tính\".",
        "",
    ]
    for v in ket_qua_vung:
        dp = v["do_phu"]
        dong += [f"## {v['ten']}", "",
                 f"- Đường chính có giới hạn tốc độ: **{dp['phan_tram_duong_chinh']}%**",
                 f"- Tất cả loại đường: **{dp['phan_tram_tat_ca']}%**",
                 f"- Camera trong gói: **{v['so_camera']}** (Cao {v['tin_cay'].get('cao', 0)}, "
                 f"Vừa {v['tin_cay'].get('vua', 0)}, Thấp {v['tin_cay'].get('thap', 0)})",
                 f"- Nguồn phụ: {v['phu_tong']} dòng, định vị được {v['phu_duoc']}, "
                 f"chưa định vị được {len(v['phu_loi'])}",
                 f"- Camera OSM không còn so với hôm trước: {len(v['da_mat'])}",
                 "", "| Loại đường | Tổng km | Km có giới hạn | Tỷ lệ |", "|---|---:|---:|---:|"]
        for d in dp["theo_loai"]:
            ty_le = "" if d["phan_tram"] is None else f"{d['phan_tram']}%"
            dong.append(f"| {d['ten']} | {d['km']} | {d['km_co_gioi_han']} | {ty_le} |")
        if v["da_mat"]:
            dong += ["", "Camera không còn trên OSM (cần xem lại): " + ", ".join(v["da_mat"])]
        if v["phu_loi"]:
            dem = {}
            for l in v["phu_loi"]:
                dem[l["ly_do"]] = dem.get(l["ly_do"], 0) + 1
            dong += ["", "Lý do chưa định vị được: " + "; ".join(f"{k}: {n}" for k, n in dem.items())]
        if v["tuyen"]:
            dong += ["", f"Tuyến có camera (nhắc theo tuyến; {v['khong_ro_tuyen']} dòng không rõ tuyến):", "",
                     "| Tuyến | Số vị trí | Km ghi trong nguồn | Có trên bản đồ |", "|---|---:|---|---|"]
            for t in v["tuyen"]:
                km = ", ".join(f"{x:g}" for x in t["km"][:12]) + (" …" if len(t["km"]) > 12 else "")
                dong.append(f"| {t['ten']} | {t['so_vi_tri']} | {km} | {'có' if t['tren_ban_do'] else 'chưa khớp'} |")
        dong.append("")
    for v in ket_qua_vung:
        ghi_json(GOC / "bao_cao" / "chua_dinh_vi" / f"{v['ma']}.json", v["phu_loi"])
    (GOC / "bao_cao").mkdir(exist_ok=True)
    (GOC / "bao_cao" / "do_phu_toc_do.md").write_text("\n".join(dong), encoding="utf-8")


# ---------------------------------------------------------------- ranh giới

def lay_ranh_gioi(pbf, tam, kv):
    """Lấy đúng vùng ranh giới của tỉnh.

    Lệnh getid -r kéo theo cả ranh giới các xã, phường bên trong, nên phải
    xuất ra GeoJSON rồi chọn đúng vùng có số hiệu của tỉnh.
    """
    so_hieu = kv["osm_relation"]
    tho = tam / f"ranh_{kv['ma']}.osm.pbf"
    tat_ca = tam / f"ranh_{kv['ma']}_tat_ca.geojson"
    ra = tam / f"ranh_{kv['ma']}.geojson"
    chay("osmium", "getid", "-r", "-O", pbf, f"r{so_hieu}", "-o", tho)
    chay("osmium", "export", "-O", "-f", "geojson", "--geometry-types=polygon",
         "-a", "type,id", tho, "-o", tat_ca)
    for vung in doc_json(tat_ca, {}).get("features", []):
        tc = vung.get("properties", {})
        if tc.get("@type") == "relation" and int(tc.get("@id", 0)) == so_hieu:
            ra.write_text(json.dumps({"type": "Feature", "properties": {},
                                      "geometry": vung["geometry"]}), encoding="utf-8")
            return ra
    raise SystemExit(f"Không dựng được ranh giới {kv['ten']} (r{so_hieu}) từ OpenStreetMap")


# ---------------------------------------------------------------- chương trình chính

def main():
    ts = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ts.add_argument("--pbf", help="file OpenStreetMap Việt Nam (.osm.pbf); có thì cắt theo tỉnh trước")
    ts.add_argument("--chi-cat", action="store_true", help="chỉ cắt theo tỉnh rồi dừng")
    ts.add_argument("--tinh", default=str(GOC / "tam" / "tinh"),
                    help="thư mục chứa file đã cắt theo tỉnh")
    ts.add_argument("--tam", default=str(GOC / "tam"), help="thư mục tạm")
    tham_so = ts.parse_args()

    tam = Path(tham_so.tam).resolve()
    thu_muc_tinh = Path(tham_so.tinh).resolve()
    thu_muc_tinh.mkdir(parents=True, exist_ok=True)
    cau_hinh = doc_json(GOC / "cau_hinh" / "khu_vuc.json")
    khu_vuc = cau_hinh["khu_vuc"]

    bay_gio = dt.datetime.now(dt.timezone(dt.timedelta(hours=7)))
    hom_nay = bay_gio.date().isoformat()
    luc_chay = bay_gio.isoformat(timespec="minutes")
    phien_ban = int(bay_gio.strftime("%Y%m%d%H%M"))

    # 1. Lấy ranh giới và cắt file theo từng khu vực (một lượt đọc cho cả bốn).
    if tham_so.pbf:
        pbf = Path(tham_so.pbf).resolve()
        cac_phan = []
        for kv in khu_vuc:
            cac_phan.append({"output": f"{kv['ma']}.osm.pbf",
                             "polygon": {"file_name": str(lay_ranh_gioi(pbf, tam, kv)),
                                         "file_type": "geojson"}})
        tep_cat = tam / "cat_tinh.json"
        tep_cat.write_text(json.dumps({"directory": str(thu_muc_tinh), "extracts": cac_phan}),
                           encoding="utf-8")
        chay("osmium", "extract", "-c", tep_cat, "-O", pbf)
        (thu_muc_tinh / "ngay_osm.txt").write_text(ngay_du_lieu_osm(pbf) or "", encoding="utf-8")
        if tham_so.chi_cat:
            print("Đã cắt xong theo tỉnh.", flush=True)
            return 0
    tep_ngay = thu_muc_tinh / "ngay_osm.txt"
    ngay_osm = (tep_ngay.read_text(encoding="utf-8").strip() if tep_ngay.exists() else "") or None

    # 2. Xử lý từng khu vực.
    muc_luc = []
    bao_cao = []
    for kv in khu_vuc:
        print(f"== {kv['ten']}", flush=True)
        tep_ra = GOC / "du_lieu" / kv["ma"] / "camera.json"
        cu = (doc_json(tep_ra, {}) or {}).get("camera", [])
        phu = doc_nguon_phu(kv["ma"])
        can_ten = frozenset(chuan_hoa_ten(r[c]) for r in phu for c in ("duong_a", "duong_b") if r.get(c)) - {""}
        can_ten |= {m for m in (doc_tuyen(r.get("dia_chi", ""))[0] for r in phu if r.get("cach_dinh_vi") == "cay_so")
                    if m and not m.startswith("ct:")}
        diem, doc = lay_camera_osm(thu_muc_tinh / f"{kv['ma']}.osm.pbf", can_ten)
        thong_ke = doc.thong_ke
        diem_phu, phu_loi = dinh_vi_nguon_phu(phu, doc)
        tuyen, khong_ro_tuyen = gom_tuyen(phu, doc)
        camera = gop_va_xuat(diem + diem_phu, cu, hom_nay)
        ma_moi = {c["id"] for c in camera}
        da_mat = sorted(c["id"] for c in cu if c["id"] not in ma_moi and c["id"].startswith("osm-"))

        sha = ghi_json(tep_ra, {
            "phien_ban": phien_ban,
            "cap_nhat_luc": luc_chay,
            "du_lieu_osm_ngay": ngay_osm,
            "khu_vuc": kv["ma"],
            "ten": kv["ten"],
            "ten_cu": kv["ten_cu"],
            "so_camera": len(camera),
            "giay_phep": "Dữ liệu OpenStreetMap © những người đóng góp OpenStreetMap (ODbL); nguồn khác ghi trong trường nguon của từng camera",
            "camera": camera,
        })
        sha_toc_do, so_doan, co_toc_do = xuat_toc_do(doc, GOC / "du_lieu" / kv["ma"] / "toc_do.json.gz",
                                                     phien_ban, luc_chay)
        print(f"   gói tốc độ: {so_doan} đoạn, {co_toc_do / 1e6:.1f} MB", flush=True)
        sha_bien_cam, tk_bien_cam = xuat_bien_cam(
            thu_muc_tinh / f"{kv['ma']}.osm.pbf", GOC / "du_lieu" / kv["ma"] / "bien_cam.json",
            phien_ban, luc_chay, kv["ma"], don_gian_hoa, ma_hoa_polyline,
            tep_bo_sung=GOC / "nguon" / "bien_cam_bo_sung.json")
        print(f"   biển cấm/làn: {tk_bien_cam}", flush=True)
        (sha_tram, sha_doan_cam), tk_tram_duong = xuat_tram_duong(
            thu_muc_tinh / f"{kv['ma']}.osm.pbf", GOC / "du_lieu" / kv["ma"],
            phien_ban, luc_chay, kv["ma"], don_gian_hoa, ma_hoa_polyline)
        print(f"   trạm/đoạn cấm: {tk_tram_duong}", flush=True)
        sha_tuyen = ghi_json(GOC / "du_lieu" / kv["ma"] / "tuyen.json", {
            "phien_ban": phien_ban,
            "cap_nhat_luc": luc_chay,
            "khu_vuc": kv["ma"],
            "ghi_chu": "Tuyến có camera nhưng chưa biết vị trí chính xác (nguồn chỉ ghi số km). "
                       "App nhắc theo tuyến, không đặt điểm.",
            "tuyen": tuyen,
            "khong_ro_tuyen": khong_ro_tuyen,
            "cao_toc_tren_ban_do": {k: sorted(v) for k, v in sorted(doc.cao_toc.items())},
        })
        muc_luc.append({"ma": kv["ma"], "ten": kv["ten"], "ten_cu": kv["ten_cu"],
                        "tep": f"du_lieu/{kv['ma']}/camera.json", "sha256": sha,
                        "so_camera": len(camera),
                        "tep_tuyen": f"du_lieu/{kv['ma']}/tuyen.json", "sha256_tuyen": sha_tuyen,
                        "so_tuyen": len(tuyen),
                        "tep_toc_do": f"du_lieu/{kv['ma']}/toc_do.json.gz", "sha256_toc_do": sha_toc_do,
                        "so_doan": so_doan, "kich_thuoc_toc_do": co_toc_do,
                        "tep_bien_cam": f"du_lieu/{kv['ma']}/bien_cam.json", "sha256_bien_cam": sha_bien_cam,
                        "so_bien_cam": tk_bien_cam["so_diem"],
                        "tep_tram": f"du_lieu/{kv['ma']}/tram.json", "sha256_tram": sha_tram,
                        "so_tram": tk_tram_duong["so_tram"],
                        "tep_doan_cam": f"du_lieu/{kv['ma']}/doan_cam.json", "sha256_doan_cam": sha_doan_cam,
                        "so_doan_cam": tk_tram_duong["so_doan"]})
        tin_cay = {}
        for c in camera:
            tin_cay[c["tin_cay"]] = tin_cay.get(c["tin_cay"], 0) + 1
        bao_cao.append({"ma": kv["ma"], "ten": kv["ten"], "so_camera": len(camera),
                        "tin_cay": tin_cay, "phu_tong": len(phu), "phu_duoc": len(diem_phu),
                        "phu_loi": phu_loi,
                        "tuyen": [{k: v for k, v in t.items() if k != "hinh"} for t in tuyen],
                        "khong_ro_tuyen": khong_ro_tuyen, "da_mat": da_mat, "do_phu": bang_do_phu(thong_ke),
                        "bien_cam": tk_bien_cam, "tram_duong": tk_tram_duong})
        print(f"   {len(camera)} camera, đường chính có giới hạn: "
              f"{bao_cao[-1]['do_phu']['phan_tram_duong_chinh']}%", flush=True)

    # 3. Mục lục để app biết có bản mới.
    ghi_json(GOC / "du_lieu" / "muc_luc.json", {
        "phien_ban": phien_ban,
        "cap_nhat_luc": luc_chay,
        "du_lieu_osm_ngay": ngay_osm,
        "khu_vuc": muc_luc,
    })
    viet_bao_cao(bao_cao, ngay_osm, luc_chay)
    print("Xong.", flush=True)


if __name__ == "__main__":
    sys.exit(main())
