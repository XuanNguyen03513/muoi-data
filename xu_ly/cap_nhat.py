#!/usr/bin/env python3
"""Bộ xử lý dữ liệu hằng ngày của Muối.

Việc làm:
1. Cắt file OpenStreetMap Việt Nam theo ranh giới từng khu vực (cau_hinh/khu_vuc.json).
2. Lấy camera tốc độ, camera đèn đỏ, camera giám sát giao thông.
3. Gộp các điểm cách nhau dưới 30 m cùng hướng, chấm mức tin cậy.
4. Xuất gói dữ liệu theo tỉnh (du_lieu/<ma>/camera.json) và mục lục có số phiên bản.
5. Đo độ phủ giới hạn tốc độ trên OpenStreetMap (bao_cao/).

Chạy:  python xu_ly/cap_nhat.py --pbf tam/vietnam.osm.pbf
Cần:   công cụ "osmium" (gói osmium-tool) và thư viện Python "osmium".
Nếu có bước nào lỗi, chương trình dừng và không ghi đè gói cũ.
"""

import argparse
import datetime as dt
import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

import osmium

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

    def __init__(self, can_nut):
        super().__init__()
        self.can_nut = can_nut
        self.toa_do = {}
        self.diem = []
        self.thong_ke = {k: {"m": 0.0, "m_co_toc_do": 0.0} for k in DUONG_CHINH + DUONG_PHU}

    def node(self, n):
        if not n.location.valid():
            return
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
                "ma_osm": f"n{n.id}",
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
        loai = hw[:-5] if hw.endswith("_link") else hw
        if loai not in self.thong_ke:
            return
        try:
            dai = osmium.geom.haversine_distance(w.nodes)
        except osmium.InvalidLocationError:
            return
        self.thong_ke[loai]["m"] += dai
        if "maxspeed" in w.tags or "maxspeed:forward" in w.tags or "maxspeed:backward" in w.tags:
            self.thong_ke[loai]["m_co_toc_do"] += dai


def lay_camera_osm(pbf):
    l1 = DocQuanHeCuongChe()
    l1.apply_file(str(pbf))
    l2 = DocChinh(l1.can_nut)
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
                "ma_osm": f"r{qh['id']}",
                "lat": lat, "lon": lon, "loai": loai,
                "huong": doc_huong(the.get("direction")),
                "gioi_han": doc_toc_do(the.get("maxspeed")),
            })
    return diem, l2.thong_ke


# ---------------------------------------------------------------- gộp, chấm tin cậy

def cham_tin_cay(cam):
    nguon = {n["ten"] for n in cam["nguon"]}
    if nguon & NGUON_CHINH_THUC or len(nguon) >= 2:
        return "cao"
    if cam["loai"] == "giam_sat" and nguon == {"osm"}:
        return "thap"   # camera giám sát trên OSM chưa chắc là camera phạt nguội
    return "vua"


def gop_va_xuat(diem, cu, hom_nay):
    """Gộp điểm gần nhau, giữ ngày thấy đầu tiên từ gói cũ."""
    ngay_dau_cu = {c["id"]: c.get("ngay_thay_dau", hom_nay) for c in (cu or [])}
    diem = sorted(diem, key=lambda d: (UU_TIEN_LOAI[d["loai"]], d["ma_osm"]))
    ket_qua = []
    for d in diem:
        d = dict(d, lat=round(d["lat"], 6), lon=round(d["lon"], 6))
        trung = next((k for k in ket_qua
                      if khoang_cach_m(k, d) < KHOANG_GOP_M and cung_huong(k, d)), None)
        if trung:
            if d["ma_osm"] not in {n["ma"] for n in trung["nguon"]}:
                trung["nguon"].append({"ten": "osm", "ma": d["ma_osm"], "ngay_thay_cuoi": hom_nay})
            trung["huong"] = trung["huong"] if trung["huong"] is not None else d["huong"]
            trung["gioi_han"] = trung["gioi_han"] or d["gioi_han"]
            continue
        ma = "osm-" + d["ma_osm"]
        ket_qua.append({
            "id": ma,
            "lat": d["lat"],
            "lon": d["lon"],
            "huong": d["huong"],
            "loai": d["loai"],
            "gioi_han": d["gioi_han"],
            "nguon": [{"ten": "osm", "ma": d["ma_osm"], "ngay_thay_cuoi": hom_nay}],
            "ngay_thay_dau": ngay_dau_cu.get(ma, hom_nay),
            "ngay_thay_cuoi": hom_nay,
            "trang_thai": "hoat_dong",
        })
    for c in ket_qua:
        c["tin_cay"] = cham_tin_cay(c)
    return ket_qua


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
                 f"- Camera lấy từ OSM: {v['so_camera']} (giảm so với hôm trước: {len(v['da_mat'])})",
                 "", "| Loại đường | Tổng km | Km có giới hạn | Tỷ lệ |", "|---|---:|---:|---:|"]
        for d in dp["theo_loai"]:
            ty_le = "" if d["phan_tram"] is None else f"{d['phan_tram']}%"
            dong.append(f"| {d['ten']} | {d['km']} | {d['km_co_gioi_han']} | {ty_le} |")
        if v["da_mat"]:
            dong += ["", "Camera không còn trên OSM (cần xem lại): " + ", ".join(v["da_mat"])]
        dong.append("")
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
        diem, thong_ke = lay_camera_osm(thu_muc_tinh / f"{kv['ma']}.osm.pbf")
        camera = gop_va_xuat(diem, cu, hom_nay)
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
            "giay_phep": "Dữ liệu © những người đóng góp OpenStreetMap, giấy phép ODbL",
            "camera": camera,
        })
        muc_luc.append({"ma": kv["ma"], "ten": kv["ten"], "ten_cu": kv["ten_cu"],
                        "tep": f"du_lieu/{kv['ma']}/camera.json", "sha256": sha,
                        "so_camera": len(camera)})
        bao_cao.append({"ma": kv["ma"], "ten": kv["ten"], "so_camera": len(camera),
                        "da_mat": da_mat, "do_phu": bang_do_phu(thong_ke)})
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
