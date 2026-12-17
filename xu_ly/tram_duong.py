"""Trạm xăng, trạm sạc, trạm dừng nghỉ và các đoạn đường cấm vượt / cấm ô tô, lấy từ OpenStreetMap.

Xuất hai gói cho mỗi khu vực:
  - du_lieu/<ma>/tram.json: trạm xăng (kèm hãng: Petrolimex, PVOIL...; không ghi hãng thì để trống),
    trạm sạc ô tô điện, trạm dừng nghỉ (trên cao tốc / quốc lộ).
  - du_lieu/<ma>/doan_cam.json: đoạn cấm vượt và đoạn cấm ô tô (cấm cả ngày hoặc theo giờ),
    mỗi đoạn là một đường nối liền (theo chiều xe chạy nếu biển chỉ áp dụng một chiều).

Dữ liệu © những người đóng góp OpenStreetMap, giấy phép ODbL.
"""

import hashlib
import json
import math
import re
from pathlib import Path

import osmium

from bien_cam import doc_gio

DUONG_O_TO = {
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "living_street",
    "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link", "service",
}
HANG_XANG = [
    ("Petrolimex", re.compile(r"petrolimex|\bplx\b", re.I)),
    ("PVOIL", re.compile(r"pv\s*-?\s*oil", re.I)),
    ("Mipec", re.compile(r"mipec", re.I)),
    ("Comeco", re.compile(r"comeco", re.I)),
    ("Saigon Petro", re.compile(r"s[aà]i\s*g[oò]n\s*petro", re.I)),
    ("Petimex", re.compile(r"petimex", re.I)),
]
HANG_SAC = [("VinFast", re.compile(r"vinfast|v-?green", re.I))]


def _hang(the, ds):
    chu = " ".join(the.get(k, "") for k in ("brand", "operator", "name", "brand:vi", "operator:vi"))
    for ten, mau in ds:
        if mau.search(chu):
            return ten
    return ""


def _cam_o_to(the):
    """(cấm cả ngày?, giờ cấm theo biển có giờ). Xét từ thẻ riêng cho ô tô tới thẻ chung."""
    ca_ngay = False
    for k in ("motorcar", "motor_vehicle", "vehicle", "access"):
        v = the.get(k)
        if v is not None:
            ca_ngay = v.strip() == "no"
            break
    gio = None
    for k in ("motorcar:conditional", "motor_vehicle:conditional", "vehicle:conditional", "access:conditional"):
        v = the.get(k)
        if v is None:
            continue
        for m in re.finditer(r"(\w+)\s*@\s*(\([^)]*\)|[^;]+)", v):
            if m.group(1) == "no":
                g = doc_gio(m.group(2))
                if g:
                    gio = (gio or []) + g
        break
    return ca_ngay, gio


class DocTramDuong(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.tram = []
        self.doan = []          # (loại, giờ, chiều, tên, dãy nút, dãy tọa độ, id đường)
        self.luu_y = []         # trường học, chợ: chỗ đông người cần đi chậm

    def _them_tram(self, loai_osm, the, lat, lon, ma):
        ten = the.get("name") or the.get("brand") or ""
        if loai_osm == "fuel":
            self.tram.append({"id": ma, "loai": "xang", "ten": ten, "hang": _hang(the, HANG_XANG),
                              "lat": round(lat, 6), "lon": round(lon, 6)})
        elif loai_osm == "charging_station":
            if the.get("motorcar") == "no":
                return          # trạm sạc xe máy, xe đạp điện
            hang = _hang(the, HANG_SAC) or (the.get("brand") or the.get("operator") or "")
            self.tram.append({"id": ma, "loai": "sac", "ten": ten, "hang": hang,
                              "lat": round(lat, 6), "lon": round(lon, 6)})
        else:
            self.tram.append({"id": ma, "loai": "dung_nghi", "ten": ten, "hang": "",
                              "lat": round(lat, 6), "lon": round(lon, 6)})

    @staticmethod
    def _loai_tram(the):
        a = the.get("amenity")
        if a in ("fuel", "charging_station"):
            return a
        if the.get("highway") in ("services", "rest_area"):
            return "dung_nghi"
        return None

    @staticmethod
    def _loai_luu_y(the):
        a = the.get("amenity")
        if a in ("school", "kindergarten"):
            return "truong"
        if a == "marketplace":
            return "cho"
        return None

    def _them_luu_y(self, loai, the, lat, lon, ban_kinh, ma):
        self.luu_y.append({"id": ma, "loai": loai, "ten": the.get("name", ""),
                           "lat": round(lat, 6), "lon": round(lon, 6), "r": int(min(ban_kinh, 150))})

    def node(self, n):
        the = {t.k: t.v for t in n.tags}
        ly = self._loai_luu_y(the)
        if ly and n.location.valid():
            self._them_luu_y(ly, the, n.location.lat, n.location.lon, 0, f"n{n.id}")
        lt = self._loai_tram(the)
        if lt and n.location.valid():
            self._them_tram(lt, the, n.location.lat, n.location.lon, f"n{n.id}")

    def way(self, w):
        the = {t.k: t.v for t in w.tags}
        try:
            toa = [(nd.location.lat, nd.location.lon) for nd in w.nodes]
            refs = [nd.ref for nd in w.nodes]
        except osmium.InvalidLocationError:
            return
        if len(toa) < 2:
            return
        ly = self._loai_luu_y(the)
        if ly and refs[0] == refs[-1]:
            pts = toa[:-1]
            la = sum(p[0] for p in pts) / len(pts)
            lo = sum(p[1] for p in pts) / len(pts)
            self._them_luu_y(ly, the, la, lo, max(_dai([(la, lo), p]) for p in pts), f"w{w.id}")
            return
        lt = self._loai_tram(the)
        if lt:
            # Trạm vẽ thành khu đất: lấy điểm giữa.
            pts = toa[:-1] if refs[0] == refs[-1] else toa
            self._them_tram(lt, the, sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts), f"w{w.id}")
            return
        if the.get("highway") not in DUONG_O_TO or the.get("area") == "yes":
            return
        ow = the.get("oneway")
        if ow in ("yes", "1", "true") or the.get("highway") in ("motorway", "motorway_link") \
                or the.get("junction") in ("roundabout", "circular"):
            mc = 1
        elif ow == "-1":
            mc = -1
        else:
            mc = 0
        if mc == -1:
            refs, toa, mc = refs[::-1], toa[::-1], 1
        ten = the.get("name") or the.get("ref") or ""
        # Cấm vượt.
        cv = the.get("overtaking")
        if cv == "no":
            self.doan.append(("cam_vuot", None, mc, ten, refs, toa, w.id))
        else:
            for k, chieu in (("overtaking:forward", 1), ("overtaking:backward", -1)):
                if the.get(k) == "no":
                    if chieu == -1:
                        self.doan.append(("cam_vuot", None, 1, ten, refs[::-1], toa[::-1], w.id))
                    else:
                        self.doan.append(("cam_vuot", None, 1, ten, refs, toa, w.id))
        # Cấm ô tô (cả ngày, hoặc theo giờ).
        ca_ngay, gio = _cam_o_to(the)
        if ca_ngay:
            self.doan.append(("cam_o_to", None, 0, ten, refs, toa, w.id))
        elif gio:
            self.doan.append(("cam_o_to", gio, 0, ten, refs, toa, w.id))


def _dai(toa):
    s = 0.0
    for a, b in zip(toa, toa[1:]):
        dy = (b[0] - a[0]) * 110540.0
        dx = (b[1] - a[1]) * 111320.0 * math.cos(math.radians((a[0] + b[0]) / 2))
        s += math.hypot(dx, dy)
    return s


def _noi_doan(ds):
    """Nối các đường liền nhau cùng loại cấm thành một đoạn, để Muối chỉ nhắc một lần khi vào đầu đoạn."""
    nhom = {}
    for d in ds:
        nhom.setdefault((d[0], json.dumps(d[1]), d[2]), []).append(d)
    ra = []
    for (loai, gio_s, chieu), cac in nhom.items():
        con = {i: d for i, d in enumerate(cac)}
        theo_dau = {}
        theo_cuoi = {}
        for i, d in con.items():
            theo_dau.setdefault(d[4][0], []).append(i)
            theo_cuoi.setdefault(d[4][-1], []).append(i)
        da = set()

        def lay(i, dao):
            d = con[i]
            return (d[4][::-1], d[5][::-1]) if dao else (d[4], d[5])

        def ke_tiep(nut, bo):
            """Đường chưa dùng bắt đầu ở nut (hoặc kết thúc ở nut, nếu cấm hai chiều thì đảo lại được)."""
            for i in theo_dau.get(nut, []):
                if i not in da and i not in bo:
                    return i, False
            if chieu == 0:
                for i in theo_cuoi.get(nut, []):
                    if i not in da and i not in bo:
                        return i, True
            return None

        # Bắt đầu từ các đường không có đường nào nối vào đầu (đầu đoạn thật), rồi tới phần còn lại.
        thu_tu = sorted(con, key=lambda i: 0 if not [j for j in theo_cuoi.get(con[i][4][0], []) if j != i] else 1)
        for i in thu_tu:
            if i in da:
                continue
            da.add(i)
            refs, toa = lay(i, False)
            refs, toa = list(refs), list(toa)
            ten = con[i][3]
            ids = [con[i][6]]
            # Nối về phía sau.
            while len(ids) < 50:
                k = ke_tiep(refs[-1], set())
                if not k:
                    break
                j, dao = k
                da.add(j)
                r2, t2 = lay(j, dao)
                refs += list(r2[1:])
                toa += list(t2[1:])
                ids.append(con[j][6])
                ten = ten or con[j][3]
            ra.append((loai, json.loads(gio_s), chieu, ten, toa, ids))
    return ra


def xuat_tram_duong(pbf, thu_muc, phien_ban, luc_chay, ma_khu_vuc, don_gian_hoa, ma_hoa_polyline):
    """Ghi tram.json và doan_cam.json. Trả về ((sha tram, sha doan), thống kê)."""
    h = DocTramDuong()
    h.apply_file(str(pbf), locations=True, idx="flex_mem")

    # Trạm dừng nghỉ: có cây xăng trong vòng 400 m thì ghi "có xăng".
    xang = [t for t in h.tram if t["loai"] == "xang"]
    for t in h.tram:
        if t["loai"] == "dung_nghi":
            t["co_xang"] = any(_dai([(t["lat"], t["lon"]), (x["lat"], x["lon"])]) < 400 for x in xang)
    # Bỏ trùng (cùng loại, cách nhau dưới 30 m: một trạm vừa vẽ điểm vừa vẽ khu đất).
    tram, luoi = [], {}
    for t in sorted(h.tram, key=lambda x: (x["loai"], x["hang"] == "", x["id"])):
        cy, cx = round(t["lat"] * 2000), round(t["lon"] * 2000)      # ô khoảng 55 m
        gan = [u for dy in (-1, 0, 1) for dx in (-1, 0, 1) for u in luoi.get((t["loai"], cy + dy, cx + dx), [])]
        if any(_dai([(u["lat"], u["lon"]), (t["lat"], t["lon"])]) < 30 for u in gan):
            continue
        tram.append(t)
        luoi.setdefault((t["loai"], cy, cx), []).append(t)

    # Trường, chợ: bỏ trùng (cùng loại, cách dưới 60 m: vừa vẽ điểm vừa vẽ khu đất).
    luu_y, luoi2 = [], {}
    for t in sorted(h.luu_y, key=lambda x: (-x["r"], x["id"])):
        cy, cx = round(t["lat"] * 1000), round(t["lon"] * 1000)
        gan = [u for dy in (-1, 0, 1) for dx in (-1, 0, 1) for u in luoi2.get((t["loai"], cy + dy, cx + dx), [])]
        if any(_dai([(u["lat"], u["lon"]), (t["lat"], t["lon"])]) < 60 + u["r"] for u in gan):
            continue
        luu_y.append(t)
        luoi2.setdefault((t["loai"], cy, cx), []).append(t)

    doan = []
    for loai, gio, chieu, ten, toa, ids in _noi_doan(h.doan):
        d = _dai(toa)
        if d < 10:
            continue
        doan.append({"id": f"w{ids[0]}", "loai": loai, "gio": gio, "chieu": chieu, "ten": ten,
                     "dai": int(round(d)), "duong": ma_hoa_polyline(don_gian_hoa(toa, 3.0)),
                     "nguon": "osm " + ",".join(f"w{i}" for i in ids[:5]) + ("…" if len(ids) > 5 else "")})

    thu_muc = Path(thu_muc)
    thu_muc.mkdir(parents=True, exist_ok=True)
    chung = {"phien_ban": phien_ban, "cap_nhat_luc": luc_chay, "khu_vuc": ma_khu_vuc,
             "giay_phep": "Dữ liệu © những người đóng góp OpenStreetMap, giấy phép ODbL"}
    b_tram = json.dumps({**chung, "giai_thich": {
        "loai": "xang = cây xăng, sac = trạm sạc ô tô điện, dung_nghi = trạm dừng nghỉ",
        "hang": "hãng theo thẻ brand/operator/name; trống là bản đồ chưa ghi hãng",
        "co_xang": "trạm dừng nghỉ có cây xăng trong vòng 400 m",
        "luu_y": "truong = trường học, mầm non; cho = chợ. r = bán kính khu đất (mét, tối đa 150)"},
        "tram": tram, "luu_y": luu_y},
        ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    b_doan = json.dumps({**chung, "giai_thich": {
        "loai": "cam_vuot = cấm vượt, cam_o_to = cấm ô tô",
        "gio": "null là cấm cả ngày; có thì [bit ngày (bit 0 = thứ Hai), phút bắt đầu, phút kết thúc] giờ Việt Nam",
        "chieu": "1 = chỉ cấm theo chiều vẽ đường (đầu -> cuối), 0 = cấm cả hai chiều",
        "duong": "encoded polyline 5 chữ số"}, "doan": doan},
        ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    (thu_muc / "tram.json").write_bytes(b_tram)
    (thu_muc / "doan_cam.json").write_bytes(b_doan)

    dem_tram = {}
    for t in tram:
        k = t["loai"] + (f" {t['hang']}" if t["hang"] else " (chưa rõ hãng)")
        dem_tram[k] = dem_tram.get(k, 0) + 1
    dem_doan = {}
    for d in doan:
        k = d["loai"] + (" (theo giờ)" if d["gio"] else "")
        dem_doan[k] = dem_doan.get(k, 0) + 1
    tk = {"so_truong": sum(1 for t in luu_y if t["loai"] == "truong"), "so_cho": sum(1 for t in luu_y if t["loai"] == "cho"),
          "so_tram": len(tram), "tram": dem_tram, "so_doan": len(doan), "doan": dem_doan,
          "kich_thuoc_tram": len(b_tram), "kich_thuoc_doan": len(b_doan)}
    return (hashlib.sha256(b_tram).hexdigest(), hashlib.sha256(b_doan).hexdigest()), tk
