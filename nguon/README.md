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

## cong_an_tuyen_quang.csv — nguồn chính thức

30 điểm do Phòng CSGT Công an tỉnh Hà Giang (nay là Tuyên Quang) công bố tại thông báo số 337
ngày 27/3/2025, áp dụng từ 10/4/2025, danh sách đăng trên Báo Tuyên Quang:
https://baotuyenquang.com.vn/phap-luat/202503/cong-an-tinh-trien-khai-he-thong-camera-giam-sat-toan-tinh-xu-ly-nghiem-vi-pham-giao-thong-39576f3/
18 điểm đặt được tọa độ. Vị trí hai nút cầu Yên Biên suy ra từ việc chỉ một cầu khớp mô tả trên bản đồ.
Chưa có danh sách chính thức nào cho phần Tuyên Quang cũ.

## cong_an_ninh_binh.csv — nguồn chính thức

Nút giao ghi trong các danh sách phạt nguội qua camera của Phòng CSGT Công an tỉnh Ninh Bình
(tháng 5 đến tháng 12/2026, đăng lại trên Soha, Gia đình và Xã hội, VNeTraffic). Chỉ lấy địa điểm và loại lỗi,
không lấy biển số. Đây là nơi camera đã ghi nhận vi phạm, không phải danh sách lắp đặt đầy đủ.
20 điểm đặt được tọa độ. Chưa có nguồn chính thức cho phần Nam Định cũ.

Tọa độ hai file trên lấy từ chỗ giao nhau của hai đường trên OpenStreetMap ngày 18/12/2026.

## Cột

khu_vuc, dia_chi, don_vi, loi_vi_pham, loai (toc_do, den_do, giam_sat), lat, lon, cach_dinh_vi,
duong_a, duong_b, nguon, ngay_lay.

Điểm có duong_a và duong_b được đặt tại chỗ hai đường cắt nhau trên OpenStreetMap; nếu hai đường
cắt nhau ở nhiều nơi cách xa nhau thì không đặt (không đoán). Điểm ghi theo cây số chưa định vị được,
được liệt kê trong bao_cao/chua_dinh_vi/.
