# Tài liệu cài đặt Hi.Events + GateHub + POS

Tài liệu này hướng dẫn cài một địa điểm nhỏ theo mô hình tự host trong LAN:

- **Hi.Events**: quản lý sự kiện, loại vé, giá vé, đơn hàng, người tham dự, phân quyền, báo cáo và xuất Excel.
- **GateHub**: nhận webhook từ Hi.Events, lưu credential tại LAN, quyết định cho qua/không cho qua cổng và ghi nhật ký.
- **POS tự viết**: bán vé tại quầy, mở/đóng ca, đối soát tiền mặt, hủy giao dịch và in bill.
- **SSO lõi**: Google, Microsoft hoặc một OIDC provider toàn hệ thống.
- **Không dùng** Box office, Reserved seating, Enterprise SSO hay Audience CRM trong thư mục `ee/`.

> Trạng thái hiện tại là POC trên branch `poc/gatehub-integration`. Chưa nối relay/tripod thật, đầu đọc QR/FaceID thật, camera snapshot thật, máy in USB/serial và MISA thật.

## 1. Kiến trúc và cổng mạng

```text
Trình duyệt quản trị ───────┐
                           ├── Hi.Events :8123 ── PostgreSQL / Redis
POS tại quầy ──────────────┤
                           └── GateHub/POS :8092 ── SQLite
                                      │
                                      ├── Webhook/API với Hi.Events
                                      ├── Máy in bill ESC/POS mạng :9100
                                      └── Gate Agent/simulator tại cổng
```

| Dịch vụ | Địa chỉ mặc định | Mục đích |
| --- | --- | --- |
| Hi.Events | `http://<IP-LAN-THẬT>:8123` | Quản trị và bán vé online |
| GateHub/POS | `http://<IP-LAN-THẬT>:8092/pos` | Bán vé tại quầy |
| GateHub health | `http://<IP-LAN-THẬT>:8092/health` | Kiểm tra dịch vụ |
| Máy in bill | `<IP-MÁY-IN-THẬT>:9100` | ESC/POS qua mạng, nếu có |

`<IP-LAN-THẬT>` và các placeholder trong tài liệu này phải được thay bằng giá trị thật của địa điểm. Không paste nguyên placeholder vào file cấu hình.

## 2. Yêu cầu chuẩn bị

- Máy chủ hoặc máy tính chạy liên tục trong LAN.
- Docker Desktop trên Windows, hoặc Docker Engine + Docker Compose trên Linux.
- Git.
- IP LAN cố định cho máy chủ, nên đặt DHCP reservation trên router.
- Tài khoản quản trị Hi.Events.
- Event và loại vé đã tạo trong Hi.Events.
- Máy in bill ESC/POS có cổng mạng nếu muốn in trực tiếp. Không có máy in vẫn in bằng trình duyệt được.

Kiểm tra Docker:

```powershell
docker --version
docker compose version
```

## 3. Lấy source

Clone fork và chuyển sang branch POC:

```powershell
git clone https://github.com/DoanNgocTan110199/Hi.Events.git
cd Hi.Events
git checkout poc/gatehub-integration
```

Nếu đã có source và đang ở branch này, cập nhật trước khi cài:

```powershell
git pull
```

## 4. Tạo file cấu hình

```powershell
cd docker\all-in-one
Copy-Item .env.example .env
notepad .env
```

Trên Linux:

```bash
cd docker/all-in-one
cp .env.example .env
nano .env
```

### 4.1. Secret bắt buộc thay

Mỗi biến dưới đây chỉ được xuất hiện **một dòng** trong `.env`. Không thêm dòng trùng ở cuối file.

| Biến | Cách đặt |
| --- | --- |
| `APP_KEY` | `base64:` + 32 byte ngẫu nhiên mã hóa base64 |
| `JWT_SECRET` | Chuỗi ngẫu nhiên dài |
| `POSTGRES_PASSWORD` | Mật khẩu riêng của site; đồng thời cập nhật mật khẩu tương ứng trong `DATABASE_URL` |
| `REDIS_PASSWORD` | Mật khẩu riêng của site |
| `GATEHUB_API_KEY` | Khóa quản trị GateHub do người triển khai tự đặt |
| `GATEHUB_CREDENTIAL_PEPPER` | Chuỗi ngẫu nhiên riêng, giữ ổn định sau khi đã có vé |
| `HI_EVENTS_WEBHOOK_SECRET` | Secret dùng chung giữa Hi.Events webhook và GateHub |
| `HI_EVENTS_API_KEY` | API key tạo trong Hi.Events, điền ở bước 7 |

Tạo chuỗi ngẫu nhiên bằng PowerShell:

```powershell
[guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")
```

Tạo `APP_KEY` bằng PowerShell:

```powershell
"base64:" + [Convert]::ToBase64String((1..32 | ForEach-Object { Get-Random -Maximum 256 }))
```

Không gửi các secret này qua chat, email hoặc commit lên Git. File `.env` chỉ nằm trên máy triển khai.

### 4.2. `X-GateHub-Key` lấy ở đâu?

`X-GateHub-Key` không phải khóa lấy từ Hi.Events. Giá trị của header này chính là `GATEHUB_API_KEY` do người triển khai tự đặt trong `docker/all-in-one/.env`.

Ví dụ cấu hình:

```env
GATEHUB_API_KEY=<chuỗi-ngẫu-nhiên-do-bạn-tự-đặt>
```

Khi gọi API quản trị GateHub:

```powershell
-H "X-GateHub-Key: <giá-trị-GATEHUB_API_KEY-trong-.env>"
```

Nếu đổi `GATEHUB_API_KEY`, phải tạo lại container GateHub và cập nhật Gate Agent/simulator đang dùng khóa cũ.

### 4.3. Cấu hình chỉ chạy trên máy chủ

Nếu chỉ mở Hi.Events trên chính máy chạy Docker, giữ các URL mặc định:

```env
VITE_FRONTEND_URL=http://localhost:8123
VITE_API_URL_CLIENT=http://localhost:8123/api
VITE_API_URL_SERVER=http://localhost:80/api
APP_CDN_URL=http://localhost:8123/storage
APP_FRONTEND_URL=http://localhost:8123
```

### 4.4. Cấu hình truy cập từ máy khác trong LAN

Lấy IPv4 thật của máy chủ bằng `ipconfig` trên Windows hoặc `ip addr` trên Linux. Sau đó đặt bốn URL công khai cùng một origin:

```env
VITE_FRONTEND_URL=http://<IP-LAN-THẬT>:8123
VITE_API_URL_CLIENT=http://<IP-LAN-THẬT>:8123/api
VITE_API_URL_SERVER=http://localhost:80/api
APP_CDN_URL=http://<IP-LAN-THẬT>:8123/storage
APP_FRONTEND_URL=http://<IP-LAN-THẬT>:8123
```

Lưu ý:

- Không trộn `localhost` và IP LAN giữa trang web/API.
- `VITE_API_URL_SERVER` là địa chỉ nội bộ trong container, giữ nguyên `http://localhost:80/api`.
- HTTP LAN chỉ dùng trong mạng tin cậy. Khi mở ra Internet hoặc mạng không tin cậy, đặt HTTPS phía trước và đổi các URL công khai sang `https://<domain>`.
- Nếu máy khác không kết nối được, mở Windows Firewall cho TCP `8123` và `8092` trong mạng Private.

### 4.5. Cấu hình GateHub và POS

Thêm hoặc kiểm tra các dòng sau trong `docker/all-in-one/.env`:

```env
GATEHUB_API_KEY=<chuỗi-ngẫu-nhiên-do-bạn-tự-đặt>
GATEHUB_CREDENTIAL_PEPPER=<chuỗi-ngẫu-nhiên-riêng>
HI_EVENTS_WEBHOOK_SECRET=<secret-webhook-riêng>
HI_EVENTS_API_URL=http://all-in-one/api
HI_EVENTS_API_KEY=
HI_EVENTS_CHECK_IN_LIST_SHORT_ID=
APP_ALLOWED_INTERNAL_WEBHOOK_HOSTS=gatehub

POS_LOCAL_TICKETS=false
POS_VENUE_NAME=<tên-địa-điểm>
POS_CURRENCY=VND
POS_PRINTER_HOST=
POS_PRINTER_PORT=9100
POS_TERMINAL_ID=pos-01
POS_TERMINAL_NAME=Quầy thu ngân
POS_DEFAULT_EVENT_ID=
```

Giải thích:

- `HI_EVENTS_API_URL=http://all-in-one/api` là địa chỉ nội bộ giữa hai container, không đổi thành IP LAN.
- `APP_ALLOWED_INTERNAL_WEBHOOK_HOSTS=gatehub` cho phép Hi.Events gọi webhook tới container GateHub trong Docker network.
- `POS_LOCAL_TICKETS=false` là chế độ thật: POS tạo vé trong Hi.Events.
- `POS_LOCAL_TICKETS=true` chỉ dùng demo/test khi chưa nối Hi.Events. Vé local không xuất hiện trong báo cáo Hi.Events.
- `POS_PRINTER_HOST` để trống nếu chưa có máy in mạng; điền IP thật của máy in nếu có.
- `POS_TERMINAL_NAME` là tên quầy hiển thị cho thu ngân. `POS_TERMINAL_ID` là mã nội bộ, thu ngân không phải nhập.
- `POS_DEFAULT_EVENT_ID` là cấu hình tùy chọn của quản trị viên để POS chọn sẵn sự kiện chính. Thu ngân chỉ nhìn thấy tên sự kiện, không phải nhập Event ID.

## 5. Khởi động hệ thống

Từ thư mục `docker/all-in-one`:

```powershell
docker compose --profile gatehub up -d --build
docker compose ps
```

Kiểm tra GateHub:

```powershell
curl.exe http://localhost:8092/health
```

Kết quả mong đợi có dạng:

```json
{"status":"ok","stats":{}}
```

Mở Hi.Events:

```text
http://localhost:8123
```

hoặc từ máy khác:

```text
http://<IP-LAN-THẬT>:8123
```

Lần đầu, tạo tài khoản quản trị tại `/auth/register`. Với cấu hình tự host mặc định `APP_SAAS_MODE_ENABLED=false` và `MAIL_MAILER=log`, email không phải điều kiện để đăng nhập lần đầu. Khi dùng thật, cấu hình SMTP riêng để gửi vé, mời thành viên và đặt lại mật khẩu.

## 6. Tạo event, loại vé và check-in list

Trong Hi.Events:

1. Tạo organizer/account nếu hệ thống yêu cầu.
2. Tạo event cho địa điểm hoặc đợt bán vé.
3. Tạo các loại vé và giá vé.
4. Kiểm tra trạng thái bán vé, số lượng và thời gian bán.
5. Tạo hoặc xác định check-in list dùng tại cổng.
6. Nếu địa điểm có một sự kiện chính, quản trị viên có thể đặt `POS_DEFAULT_EVENT_ID` trong `.env` để POS chọn sẵn. Thu ngân không cần biết Event ID.

POS chỉ bán các sản phẩm loại `TICKET` còn khả dụng. Reserved seating không được triển khai trong giai đoạn này.

## 7. Tạo Hi.Events API key cho POS

POS cần API key có quyền ghi để tải loại vé, tạo attendee và hủy attendee khi void giao dịch.

1. Đăng nhập Hi.Events bằng tài khoản có quyền quản trị event.
2. Vào **Settings → API keys**.
3. Tạo API key mới, không chọn read-only.
4. Sao chép khóa ngay khi hệ thống hiển thị.
5. Điền vào `.env`:

```env
HI_EVENTS_API_KEY=<api-key-vừa-tạo>
```

6. Tạo lại GateHub để nhận cấu hình mới:

```powershell
docker compose --profile gatehub up -d --force-recreate gatehub
```

Không đưa API key này cho nhân viên POS và không nhập vào trình duyệt. Chỉ GateHub ở phía máy chủ sử dụng khóa.

## 8. Cấu hình webhook Hi.Events → GateHub

Trong Hi.Events, tạo webhook cho event với URL nội bộ Docker:

```text
http://gatehub:8092/webhooks/hi-events
```

Đặt secret của webhook trùng `HI_EVENTS_WEBHOOK_SECRET` trong `.env`.

Chọn tối thiểu các sự kiện:

- `attendee.created`
- `attendee.updated`
- `attendee.cancelled`
- `order.created`
- `order.updated`
- `order.cancelled`
- `order.marked_as_paid`

Webhook giúp vé bán online hoặc tạo trực tiếp trong Hi.Events được nạp vào GateHub. Vé bán từ POS được nạp ngay vào GateHub, không phải chờ webhook.

## 9. Đồng bộ check-in ngược về Hi.Events

GateHub quyết định mở cổng tại LAN trước, sau đó đồng bộ check-in về Hi.Events qua outbox.

Lấy `short_id` của check-in list bằng API:

```powershell
curl.exe http://localhost:8123/api/events/<EVENT-ID>/check-in-lists `
  -H "Authorization: Bearer <HI_EVENTS_API_KEY>" `
  -H "Accept: application/json"
```

Điền giá trị vào `.env`:

```env
HI_EVENTS_CHECK_IN_LIST_SHORT_ID=<short-id-của-check-in-list>
```

Tạo lại GateHub:

```powershell
docker compose --profile gatehub up -d --force-recreate gatehub
```

Sau khi có lượt qua cổng, gọi đồng bộ:

```powershell
curl.exe -X POST http://localhost:8092/api/v1/sync/hi-events/check-ins `
  -H "X-GateHub-Key: <giá-trị-GATEHUB_API_KEY>"
```

Nếu Hi.Events tạm thời không truy cập được, bản ghi vẫn ở trạng thái chờ để gửi lại; quyết định mở cổng tại LAN không bị chặn.

## 10. Tạo nhân viên POS

Quản trị viên tạo nhân viên bằng khóa GateHub. Đổi mã, tên và PIN mẫu trước khi dùng thật:

```powershell
curl.exe -X POST http://localhost:8092/api/v1/pos/operators `
  -H "Content-Type: application/json" `
  -H "X-GateHub-Key: <giá-trị-GATEHUB_API_KEY>" `
  -d '{"code":"nv01","name":"Nhân viên 1","pin":"1234"}'
```

Mỗi nhân viên nên có mã và PIN riêng. PIN được lưu dạng hash; phiên POS hết hạn sau 12 giờ.

## 11. Bán vé tại POS

Mở:

```text
http://localhost:8092/pos
```

hoặc từ máy quầy khác:

```text
http://<IP-LAN-THẬT>:8092/pos
```

Quy trình:

1. Đăng nhập bằng mã nhân viên và PIN.
2. Nhập mã quầy, tiền đầu ca và bấm **Mở ca**.
3. Kiểm tra tên sự kiện đang chọn; đổi sự kiện bằng danh sách tên nếu cần.
4. Chạm vào loại vé khách muốn mua; loại vé được tải tự động theo tên và giá.
5. Tăng/giảm số lượng trong giỏ nếu cần.
6. Nhập tên/email khách nếu cần.
7. Chọn tiền mặt, chuyển khoản, thẻ hoặc comp.
8. Nhập tiền khách đưa nếu thanh toán tiền mặt.
9. Bấm **Thu tiền và xuất vé**.
10. In bill bằng trình duyệt hoặc ESC/POS.
11. Cuối ca, đếm tiền mặt và bấm **Đóng ca** để xem tiền dự kiến và chênh lệch.

POS dùng `idempotency_key` cho mỗi giao dịch để bấm lại không tạo vé trùng. Nếu việc tạo vé bị dở dang, giao dịch ở trạng thái `PARTIAL` và có thể tiếp tục bằng cùng khóa.

Hủy giao dịch:

- Chỉ hủy giao dịch đã hoàn tất và chưa có vé nào qua cổng.
- Bắt buộc nhập lý do.
- POS hủy attendee trong Hi.Events và khóa credential trong GateHub.

## 12. In bill

### In bằng trình duyệt

Sau khi bán vé, bấm **In bằng trình duyệt**. Cách này dùng được với máy in đã cài driver trên máy quầy.

### In ESC/POS qua mạng

Đặt IP thật của máy in trong `.env`:

```env
POS_PRINTER_HOST=<IP-MÁY-IN-THẬT>
POS_PRINTER_PORT=9100
```

Tạo lại GateHub:

```powershell
docker compose --profile gatehub up -d --force-recreate gatehub
```

Bill ESC/POS gồm chi tiết vé, tổng tiền, tiền khách đưa/thừa, QR từng vé, lệnh cắt giấy và tùy chọn mở ngăn kéo tiền.

Nếu chưa cấu hình máy in, lệnh ESC/POS được ghi `QUEUED`; nhân viên vẫn in bằng trình duyệt được. Máy in USB/serial cần Gate Agent trên máy quầy, chưa có trong POC hiện tại.

## 13. Kiểm tra soát vé bằng simulator

Sau khi bán hoặc tạo một vé, lấy `attendee.public_id` của vé. Từ thư mục gốc source:

```powershell
cd gatehub
python -m app.simulator --api-key <giá-trị-GATEHUB_API_KEY> --gate gate-01 scan <attendee-public-id>
```

Lần quét đầu mong đợi:

```text
TRIPOD: OPEN
```

Quét lại cùng vé mong đợi:

```text
TRIPOD: KEEP CLOSED
```

Lý do từ chối lần hai là vé đã được redeem. Không dùng vé của khách thật để test hai lần.

Xem nhật ký qua cổng:

```powershell
python -m app.simulator --api-key <giá-trị-GATEHUB_API_KEY> --gate gate-01 passages
```

## 14. SSO lõi

Không dùng Enterprise SSO. Hi.Events lõi hỗ trợ Google, Microsoft hoặc một OIDC provider toàn hệ thống.

Cấu hình một trong các nhóm sau trong `.env`:

```env
SSO_GOOGLE_CLIENT_ID=
SSO_GOOGLE_CLIENT_SECRET=

SSO_MICROSOFT_CLIENT_ID=
SSO_MICROSOFT_CLIENT_SECRET=

SSO_OIDC_ISSUER=
SSO_OIDC_CLIENT_ID=
SSO_OIDC_CLIENT_SECRET=
SSO_OIDC_NAME=
SSO_OIDC_LOGO_URL=
SSO_OIDC_TRUST_EMAIL=false
SSO_PASSWORD_LOGIN_DISABLED=false
SSO_ALLOW_PRIVATE_ISSUERS=false
```

Redirect URI đăng ký với nhà cung cấp:

```text
<APP_FRONTEND_URL>/sso/callback
```

Lưu ý:

- Chỉ bật `SSO_PASSWORD_LOGIN_DISABLED=true` sau khi test SSO thành công và còn đường quản trị dự phòng.
- Chỉ bật `SSO_OIDC_TRUST_EMAIL=true` khi IdP xác thực email đáng tin cậy.
- Chỉ bật `SSO_ALLOW_PRIVATE_ISSUERS=true` cho IdP nội bộ tin cậy, ví dụ Keycloak trong LAN.
- Sau khi đổi cấu hình SSO, tạo lại container `all-in-one`.

## 15. Cập nhật source

Trước khi cập nhật, sao lưu `.env` và dữ liệu theo mục 16.

```powershell
git pull
cd docker\all-in-one
docker compose --profile gatehub up -d --build
docker compose ps
curl.exe http://localhost:8092/health
```

Sau cập nhật, test tối thiểu đăng nhập Hi.Events, tải loại vé POS, bán một vé test, in bill và quét vé hai lần.

## 16. Sao lưu và khôi phục

Dữ liệu quan trọng gồm:

- File `docker/all-in-one/.env` chứa secret.
- Volume PostgreSQL `pgdata`.
- Volume Redis `redisdata`.
- Volume GateHub `gatehubdata`, chứa SQLite của GateHub/POS.

Tên volume thực tế có tiền tố theo thư mục Compose. Xem bằng:

```powershell
docker volume ls
```

Trước khi sao lưu hoặc khôi phục, dừng hệ thống để tránh ghi dở dang:

```powershell
docker compose --profile gatehub down
```

Không dùng `docker compose down -v` trong vận hành thường ngày vì lệnh này xóa volume dữ liệu.

Quy trình sao lưu/khôi phục chính thức của từng địa điểm cần được test trên máy dự phòng trước khi đưa vào vận hành. Không coi bản sao lưu là dùng được nếu chưa từng khôi phục thử.

## 17. Xử lý lỗi thường gặp

### Đăng ký được nhưng đăng nhập báo `Unauthenticated.`

Nguyên nhân thường gặp là trộn `localhost` và IP LAN, khiến cookie đăng nhập không được trình duyệt lưu/gửi đúng origin.

Kiểm tra bốn URL công khai ở mục 4.4 cùng dùng một địa chỉ, tạo lại container và đăng nhập bằng cửa sổ ẩn danh:

```powershell
docker compose --profile gatehub up -d --force-recreate
```

### Máy khác trong LAN không mở được trang

- Kiểm tra máy chủ và máy quầy cùng mạng.
- Kiểm tra IP LAN thật của máy chủ.
- Mở Windows Firewall TCP `8123` và `8092` cho mạng Private.
- Kiểm tra container bằng `docker compose ps` và `docker compose logs --tail=100`.

### POS không tải được loại vé

- Kiểm tra đã chọn đúng tên sự kiện.
- Kiểm tra `HI_EVENTS_API_KEY` đã điền và không phải read-only.
- Kiểm tra `HI_EVENTS_API_URL=http://all-in-one/api`.
- Tạo lại GateHub sau khi đổi `.env`.
- Kiểm tra event có loại vé `TICKET` còn khả dụng.

### API GateHub trả `401`

Header `X-GateHub-Key` chưa trùng `GATEHUB_API_KEY` trong `.env`, hoặc GateHub chưa được tạo lại sau khi đổi khóa.

### API GateHub trả `503`

Thường do chưa cấu hình `GATEHUB_API_KEY`, `HI_EVENTS_API_URL` hoặc `HI_EVENTS_API_KEY`. Đọc trường `detail` trong response để biết biến còn thiếu.

### Webhook không tới GateHub

- URL phải là `http://gatehub:8092/webhooks/hi-events` khi chạy cùng Docker Compose.
- `APP_ALLOWED_INTERNAL_WEBHOOK_HOSTS=gatehub`.
- Secret webhook trong Hi.Events phải trùng `HI_EVENTS_WEBHOOK_SECRET`.
- Đã chọn đủ sự kiện attendee/order ở mục 8.

### In ESC/POS thất bại

- Kiểm tra IP máy in và cổng `9100`.
- Từ máy chủ, kiểm tra kết nối TCP tới máy in.
- Kiểm tra máy in có hỗ trợ ESC/POS và QR command.
- Thử in bằng trình duyệt để phân biệt lỗi máy in/driver với lỗi mạng.

### Vé quét lần đầu đã bị từ chối

- Kiểm tra vé có bị hủy hoặc chưa active trong Hi.Events không.
- Kiểm tra webhook đã nạp credential vào GateHub chưa.
- Vé bán từ POS phải được nạp ngay; nếu giao dịch `PARTIAL`, xử lý tiếp giao dịch trước khi cho khách qua cổng.
- Xem nhật ký passage để biết `reason`.

## 18. Bảo mật và licence

- Giữ **“Powered by Hi.Events”** trên trang và email nếu dùng bản AGPL.
- Không bật chức năng trong `ee/` ở production nếu chưa có licence thương mại.
- Không dùng `APP_LICENCE_KEY=development` cho địa điểm thật.
- POS/GateHub là module độc lập, không copy code Box office Enterprise.
- Chỉ cấp `GATEHUB_API_KEY` cho máy quản trị/Gate Agent trong LAN.
- Không công khai cổng `8092` ra Internet.
- Đổi toàn bộ secret mẫu và PIN mẫu trước khi vận hành.
- HTTP LAN chỉ phù hợp mạng tin cậy; triển khai Internet phải dùng HTTPS.
- Sao lưu `.env` ở nơi riêng, có kiểm soát truy cập.

## 19. Checklist nghiệm thu một địa điểm

- [ ] Máy chủ có IP LAN cố định.
- [ ] Hi.Events mở được từ máy quản trị và máy quầy.
- [ ] Đăng nhập Hi.Events qua LAN thành công.
- [ ] Event, loại vé, giá vé và check-in list đã đúng.
- [ ] API key POS có quyền ghi và chỉ nằm trong `.env` máy chủ.
- [ ] Webhook attendee/order gửi thành công tới GateHub.
- [ ] Nhân viên POS có mã/PIN riêng.
- [ ] Mở ca, bán vé tiền mặt và tính tiền thừa đúng.
- [ ] Vé POS xuất hiện trong Hi.Events.
- [ ] Bill in được, QR trên bill đọc được.
- [ ] Quét vé lần đầu được `ALLOW`, lần hai bị `DENY`.
- [ ] Hủy giao dịch chưa qua cổng thành công; vé đã qua cổng không hủy được.
- [ ] Đóng ca và đối soát tiền mặt đúng.
- [ ] Đồng bộ check-in ngược về Hi.Events thành công.
- [ ] Đã sao lưu `.env` và volume, đã khôi phục thử.
- [ ] Không còn secret mẫu, PIN mẫu hoặc placeholder trong cấu hình thật.

## 20. Giới hạn hiện tại

Chưa có trong POC:

- Điều khiển relay/tripod thật.
- Đầu đọc QR và FaceID terminal thật.
- Camera chụp snapshot mỗi lượt qua cổng.
- Máy in bill USB/serial qua Gate Agent.
- Connector MISA meInvoice thật; hiện mới xếp hàng invoice request.
- Reserved seating.
- PostgreSQL cho GateHub; SQLite phù hợp POC một địa điểm.
- Giao diện quản trị GateHub đầy đủ và phân quyền operator nâng cao.

Các phần thiết bị và MISA chỉ triển khai tiếp khi có thiết bị, tài liệu API và thông tin liên hệ tương ứng.
