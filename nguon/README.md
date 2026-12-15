# Nguồn camera ngoài OpenStreetMap

Mỗi file CSV là một nguồn. Bộ xử lý hằng ngày đọc tất cả file ở đây và ghi tên nguồn vào từng camera.

## cong_an_ha_noi.csv — nguồn chính thức

Danh sách vị trí camera AI do Công an TP Hà Nội công bố, đăng trên báo Tiền Phong ngày 02/04/2026
(bài "Công bố vị trí 1.837 camera AI tại Hà Nội và các điểm dự kiến lắp thêm").
Danh sách gốc là ảnh chụp bảng; chép tay ngày 16/12/2026, giữ nguyên chữ trong bảng
(chỉ sửa "P.V.Đồng" thành "Phạm Văn Đồng" và "Phạm Tấn Tài" thành "Phạm Tuấn Tài").

- Đợt 1: 195 vị trí, 1.837 camera AI đang hoạt động. Nguồn `cong_an`, mức tin cậy **Cao**.
- Đợt 2: 276 vị trí, 2.460 camera AI dự kiến đưa vào dùng từ tháng 7/2026. Nguồn `cong_an_du_kien`,
  mức tin cậy **Vừa** (danh sách dự kiến); có thêm một nguồn khác cùng ghi thì nâng lên Cao.

## kiemtraphatnguoi.csv — nguồn phụ, chưa kiểm chứng

Lấy từ kiemtraphatnguoi.com ngày 16/12/2026: địa điểm ghi nhận vi phạm, kèm đội CSGT quản lý.
Mức tin cậy **Thấp**; trùng vị trí với nguồn khác thì nâng lên.

## Cột

khu_vuc, dia_chi, don_vi, loi_vi_pham, loai (toc_do, den_do, giam_sat), lat, lon, cach_dinh_vi,
duong_a, duong_b, nguon, ngay_lay.

Điểm có duong_a và duong_b được đặt tại chỗ hai đường cắt nhau trên OpenStreetMap; nếu hai đường
cắt nhau ở nhiều nơi cách xa nhau thì không đặt (không đoán). Điểm ghi theo cây số chưa định vị được,
được liệt kê trong bao_cao/chua_dinh_vi/.
