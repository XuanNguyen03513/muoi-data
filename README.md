# muoi-data

Dữ liệu camera và quy tắc đường đi cho trợ lý lái xe **Muối** (ứng dụng Android dùng riêng).

Kho này **chỉ** chứa dữ liệu công khai: vị trí camera, giới hạn tốc độ, quy tắc đường đi.
Không có lộ trình, lịch sử đi lại, hồ sơ xe hay biển số.

## Có gì trong kho

| Thư mục | Nội dung |
|---|---|
| `cau_hinh/khu_vuc.json` | Danh sách khu vực đang làm: Hà Nội, Tuyên Quang, Phú Thọ, Ninh Bình (địa giới hiện hành, kèm tên tỉnh cũ) |
| `xu_ly/` | Bộ xử lý dữ liệu (Python) |
| `du_lieu/muc_luc.json` | Mục lục: số phiên bản, ngày cập nhật, mã kiểm tra từng gói |
| `du_lieu/<khu-vuc>/camera.json` | Gói camera của từng khu vực |
| `bao_cao/do_phu_toc_do.md` | Tỷ lệ đường có ghi giới hạn tốc độ trên OpenStreetMap |
| `.github/workflows/` | Lịch chạy tự động mỗi ngày trên GitHub Actions |

## Cập nhật hằng ngày

Mỗi ngày lúc 3 giờ 30 sáng (giờ Việt Nam), GitHub Actions tự:

1. Tải file OpenStreetMap Việt Nam từ Geofabrik.
2. Cắt theo ranh giới bốn khu vực.
3. Lấy camera (cả hai cách gắn thẻ camera tốc độ trên OpenStreetMap, cùng camera giám sát giao thông).
4. Gộp các điểm cách nhau dưới 30 m cùng hướng, chấm mức tin cậy.
5. Ghi gói mới và báo cáo độ phủ giới hạn tốc độ.

Nếu một bước bị lỗi, không có gì bị ghi đè: app tiếp tục dùng gói cũ và hiện ngày cập nhật.

Muốn chạy ngay: thẻ **Actions** → **Cập nhật dữ liệu hằng ngày** → **Run workflow**.

## Mỗi camera gồm

| Trường | Ý nghĩa |
|---|---|
| `id` | Mã camera |
| `lat`, `lon` | Vị trí |
| `huong` | Hướng camera nhìn, tính bằng độ (0 = Bắc, 90 = Đông); `null` là chưa rõ |
| `loai` | `toc_do`, `den_do`, `giam_sat` (phạt nguội), `di_dong` |
| `gioi_han` | Giới hạn tốc độ tại điểm (km/h), nếu có |
| `nguon` | Danh sách nguồn, mỗi nguồn có ngày thấy lần cuối |
| `ngay_thay_dau`, `ngay_thay_cuoi` | Ngày thấy lần đầu và lần cuối |
| `trang_thai` | `hoat_dong`, `nghi_hong`, `da_thao` |
| `tin_cay` | `cao`, `vua`, `thap` |

**Mức tin cậy:** Cao khi có nguồn chính thức, hoặc hai nguồn độc lập, hoặc chủ dự án đã xác nhận.
Vừa khi chỉ có một nguồn. Thấp khi chưa kiểm chứng hoặc nghi hỏng; khi đó Muối nói rõ "chưa chắc".

## Nguồn và giấy phép

Xem [GIAY_PHEP_DU_LIEU.md](GIAY_PHEP_DU_LIEU.md). Dữ liệu OpenStreetMap © những người đóng góp OpenStreetMap, giấy phép ODbL.

Cảnh báo của Muối chỉ hỗ trợ, không thay trách nhiệm của người lái.
