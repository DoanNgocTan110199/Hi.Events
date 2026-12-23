# GateHub POC

Tài liệu cài đặt đầy đủ: [INSTALLATION.md](INSTALLATION.md).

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

- Điều khiển relay/tripod thật, đầu đọc QR thật, camera snapshot thật, máy in bill USB/serial và FaceID terminal thật. Các thiết bị này sẽ nằm ở Gate Agent và gọi API của GateHub.
- Gọi MISA meInvoice thật; hiện mới xếp hàng invoice request.
- Giao diện quản trị GateHub đầy đủ, phân quyền operator nâng cao và PostgreSQL. SQLite phù hợp POC một site; khi triển khai nhiều site hoặc tải cao cần chuyển sang PostgreSQL.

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

## Box office / POS tự viết

POS là module độc lập trong GateHub, không dùng code Box office trong `ee/`. Giao diện bán vé ở:

```text
http://localhost:8092/pos
```

POS hỗ trợ nhân viên đăng nhập bằng mã + PIN, mở/đóng ca, tiền đầu ca, tự tải danh sách sự kiện và loại vé theo tên để thu ngân không phải nhập ID, giỏ vé, tiền mặt/chuyển khoản/thẻ/comp, nút tiền khách đưa nhanh, tiền thừa, hủy giao dịch có lý do, đối soát tiền mặt cuối ca. Vé bán tại POS được tạo trong Hi.Events qua API, đồng thời credential được nạp ngay vào GateHub để soát tại cổng. Giao dịch dùng `idempotency_key` để bấm lại không tạo vé trùng; nếu tạo vé dở dang, giao dịch ở trạng thái `PARTIAL` và gọi lại cùng khóa sẽ tạo tiếp phần còn thiếu.

Tạo API key có quyền ghi trong Hi.Events tại **Settings → API keys**, rồi cấu hình:

```env
HI_EVENTS_API_URL=http://all-in-one/api
HI_EVENTS_API_KEY=<api-key-cua-hi-events>
POS_LOCAL_TICKETS=false
POS_VENUE_NAME=<ten-dia-diem>
POS_CURRENCY=VND
POS_PRINTER_HOST=
POS_PRINTER_PORT=9100
```

Tạo nhân viên POS bằng khóa quản trị GateHub:

```bash
curl -X POST http://localhost:8092/api/v1/pos/operators \
  -H "Content-Type: application/json" \
  -H "X-GateHub-Key: <GATEHUB_API_KEY>" \
  -d '{"code":"nv01","name":"Nhân viên 1","pin":"1234"}'
```

Đổi PIN mẫu trước khi dùng thật. `POS_LOCAL_TICKETS=true` chỉ dành cho demo/test không nối Hi.Events; vé local không xuất hiện trong báo cáo Hi.Events.

### In bill

- In bằng trình duyệt từ màn hình POS.
- In ESC/POS qua máy in mạng TCP, thường cổng `9100`, bằng cách đặt `POS_PRINTER_HOST` thành IP thật của máy in.
- Bill gồm chi tiết vé, tổng tiền, tiền khách đưa/thừa, QR từng vé, lệnh cắt giấy và tùy chọn mở ngăn kéo tiền.
- Chưa có máy in thì lệnh in được ghi `QUEUED`, nhân viên vẫn in bằng trình duyệt được.

Máy in USB/serial cần Gate Agent chạy trên máy quầy để chuyển tiếp; bản hiện tại hỗ trợ trực tiếp máy in mạng và in trình duyệt.

## SSO lõi

Không dùng Enterprise SSO. Bản lõi Hi.Events đã hỗ trợ Google, Microsoft hoặc một OIDC provider toàn hệ thống qua các biến trong `docker/all-in-one/.env.example`:

```env
SSO_GOOGLE_CLIENT_ID=
SSO_GOOGLE_CLIENT_SECRET=
SSO_MICROSOFT_CLIENT_ID=
SSO_MICROSOFT_CLIENT_SECRET=
SSO_OIDC_ISSUER=
SSO_OIDC_CLIENT_ID=
SSO_OIDC_CLIENT_SECRET=
SSO_OIDC_NAME=
SSO_OIDC_TRUST_EMAIL=false
SSO_PASSWORD_LOGIN_DISABLED=false
```

Redirect URI đăng ký với nhà cung cấp là `<APP_FRONTEND_URL>/sso/callback`. Chỉ bật `SSO_PASSWORD_LOGIN_DISABLED=true` sau khi đã test SSO và còn đường quản trị dự phòng. `SSO_ALLOW_PRIVATE_ISSUERS=true` chỉ dùng cho IdP nội bộ tin cậy, ví dụ Keycloak trong LAN.

## Reserved seating

Không triển khai trong giai đoạn này. POS bán vé vào cổng theo loại vé/số lượng; chỉ thiết kế sơ đồ ghế khi có khách yêu cầu ghế đánh số.
