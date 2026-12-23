# GateHub POC

GateHub là lớp soát vé tại LAN đứng giữa Hi.Events và cổng tripod. Hi.Events vẫn quản lý sự kiện, giá vé, đơn hàng, người tham dự, phân quyền và báo cáo. GateHub nhận webhook, lưu credential tại chỗ, quyết định `ALLOW`/`DENY` ngay trong LAN và ghi nhật ký mỗi lượt qua cổng.

## Phạm vi POC hiện tại

Đã có:

- Nhận webhook `attendee.*` và `order.*` từ Hi.Events, kiểm tra chữ ký HMAC-SHA256 ở header `Signature`.
- Lưu credential theo hash của `attendee.public_id`; QR có thể chứa trực tiếp `public_id` hoặc URL kết thúc bằng `public_id`.
- Redeem nguyên tử bằng SQLite transaction: cùng một vé quét đồng thời ở nhiều cổng chỉ một cổng được `ALLOW`.
- Từ chối vé không tồn tại, vé hủy/chưa active và vé đã dùng; kết quả vé đã dùng kèm cổng/thời gian redeem đầu tiên.
- Mở thủ công bắt buộc có operator + lý do.
- Nhật ký passage gồm cổng, loại credential (`qr`, `face`, `card`, `manual`), quyết định, lý do, operator và `snapshot_ref`.
- Outbox đồng bộ check-in ngược về Hi.Events qua check-in list.
- Hàng đợi invoice request theo `order_id` để connector MISA xử lý sau, chống tạo trùng khi webhook gửi lại.
- Gate simulator CLI giả lập quyết định mở/khóa tripod.

Chưa có trong POC này:

- Điều khiển relay/tripod thật, đầu đọc QR thật, camera snapshot thật, máy in bill ESC/POS và FaceID terminal thật. Các thiết bị này sẽ nằm ở Gate Agent và gọi API của GateHub.
- Gọi MISA meInvoice thật; hiện mới xếp hàng invoice request.
- Giao diện quản trị GateHub, phân quyền operator và PostgreSQL. SQLite phù hợp POC một site; khi triển khai nhiều site hoặc tải cao cần chuyển sang PostgreSQL.

## Chạy cùng Hi.Events all-in-one

Thêm các biến sau vào `docker/all-in-one/.env`. Thay toàn bộ giá trị `change-me...` bằng secret riêng của site:

```env
GATEHUB_API_KEY=change-me-gatehub-key
GATEHUB_CREDENTIAL_PEPPER=change-me-credential-pepper
HI_EVENTS_WEBHOOK_SECRET=change-me-webhook-secret
HI_EVENTS_API_URL=http://all-in-one/api
HI_EVENTS_CHECK_IN_LIST_SHORT_ID=
APP_ALLOWED_INTERNAL_WEBHOOK_HOSTS=gatehub
```

`APP_ALLOWED_INTERNAL_WEBHOOK_HOSTS=gatehub` là bắt buộc trong Docker network vì Hi.Events mặc định chặn webhook tới địa chỉ private/internal để chống SSRF.

Khởi động Hi.Events kèm profile GateHub:

```bash
cd docker/all-in-one
docker compose --profile gatehub up -d --build
```

Kiểm tra:

```bash
curl http://localhost:8092/health
```

GateHub lắng nghe cổng `8092`. Trong mạng Docker, Hi.Events gọi webhook tới:

```text
http://gatehub:8092/webhooks/hi-events
```

Trong Hi.Events, tạo webhook cho event và chọn tối thiểu:

- `attendee.created`
- `attendee.updated`
- `attendee.cancelled`
- `order.created`
- `order.updated`
- `order.cancelled`
- `order.marked_as_paid`

Đặt secret của webhook trùng `HI_EVENTS_WEBHOOK_SECRET`.

## Đồng bộ check-in ngược về Hi.Events

Lấy `short_id` của check-in list mặc định bằng API `GET /events/{eventId}/check-in-lists`, điền vào:

```env
HI_EVENTS_CHECK_IN_LIST_SHORT_ID=<short-id-cua-check-in-list>
```

Sau khi có lượt `ALLOW`, gọi đồng bộ outbox:

```bash
curl -X POST http://localhost:8092/api/v1/sync/hi-events/check-ins \
  -H "X-GateHub-Key: <GATEHUB_API_KEY>"
```

GateHub gọi `POST /public/check-in-lists/{shortId}/check-ins` với `public_id` của attendee. Nếu Hi.Events tạm thời không truy cập được, outbox vẫn ở trạng thái `PENDING` để gửi lại; việc mở cổng tại LAN không bị chặn.

## API cho Gate Agent

Mọi API quản trị/cổng yêu cầu header `X-GateHub-Key`.

Quét QR:

```bash
curl -X POST http://localhost:8092/api/v1/gates/gate-01/scan \
  -H "Content-Type: application/json" \
  -H "X-GateHub-Key: <GATEHUB_API_KEY>" \
  -d '{"credential":"<attendee-public-id>","credential_type":"qr","snapshot_ref":"cam/gate-01/2026-12-23T08-40-00.jpg"}'
```

Kết quả `ALLOW` nghĩa là Gate Agent được phát relay mở tripod. `DENY` nghĩa là giữ cổng đóng và hiển thị `reason`.

Mở thủ công:

```bash
curl -X POST http://localhost:8092/api/v1/gates/gate-01/manual-open \
  -H "Content-Type: application/json" \
  -H "X-GateHub-Key: <GATEHUB_API_KEY>" \
  -d '{"operator":"guard-01","reason":"QR damaged","attendee_public_id":"<attendee-public-id>"}'
```

Xem nhật ký và hàng đợi hóa đơn:

```bash
curl http://localhost:8092/api/v1/passages -H "X-GateHub-Key: <GATEHUB_API_KEY>"
curl http://localhost:8092/api/v1/invoice-requests -H "X-GateHub-Key: <GATEHUB_API_KEY>"
```

## Gate simulator

Chạy từ thư mục `gatehub/`:

```bash
python -m app.simulator --api-key <GATEHUB_API_KEY> --gate gate-01 scan <attendee-public-id>
python -m app.simulator --api-key <GATEHUB_API_KEY> --gate gate-01 passages
python -m app.simulator --api-key <GATEHUB_API_KEY> sync-check-ins
```

Simulator in `TRIPOD: OPEN` khi GateHub trả `ALLOW`, và `TRIPOD: KEEP CLOSED` khi trả `DENY`.

## Test

Core test dùng thư viện chuẩn của Python, không cần cài FastAPI:

```bash
cd gatehub
python -m unittest discover -s tests -v
```

## Lưu ý bảo mật

- Không dùng secret mẫu trong môi trường thật.
- `GATEHUB_API_KEY` chỉ cấp cho Gate Agent/máy quản trị trong LAN.
- HTTP LAN chỉ phù hợp POC trong mạng tin cậy. Triển khai thật nên dùng HTTPS hoặc mạng riêng có kiểm soát truy cập.
- `snapshot_ref` hiện chỉ là tham chiếu file/URL do Gate Agent cung cấp; chính sách lưu trữ, thời hạn giữ ảnh và quyền xem ảnh cần chốt trước khi nối camera thật.
