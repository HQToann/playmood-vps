# Báo cáo Đánh giá Khả năng Chịu tải Hệ thống PlayMood (4 VMs) bằng Grafana k6

## 1. Kiến trúc & Cấu hình Kiểm thử
- **Cụm 4 máy ảo:**
  - **VM1 (`192.168.1.10`, 2 vCPU, 3.3 GiB RAM):** K3s + Traefik Ingress + `playmood-web` (2 Pods, Gunicorn `2 workers × 2 threads = 4 threads/Pod`, RAM limit `512Mi`) + `playmood-realtime` (1 Pod, Uvicorn async, RAM limit `256Mi`).
  - **VM2 (`192.168.1.20`):** `playmood-recommender` (Docker, Kafka consumer + Cosine CF).
  - **VM3 (`192.168.1.30`):** PostgreSQL 15 + Redis 7.4 (`512MB`).
  - **VM4 (`192.168.1.40`):** Apache Kafka KRaft `3.8.1` (`1` partition/topic).
- **Công cụ & Kịch bản:** Grafana `k6 v2.4.0`, kịch bản [loadtest.js](./loadtest.js) chạy đồng thời 3 luồng:
  1. `http_read`: `GET /health/?type=readiness`, `GET /api/v1/music/songs/trending/`, `GET /api/v1/recommendations/for-you/?page_size=5`
  2. `play_pipeline`: `POST /api/v1/music/songs/<id>/play/` (kích hoạt Kafka -> Recommender -> Postgres/Redis)
  3. `ws_realtime`: WebSocket `ws://192.168.1.10/ws/chat/global/` (xác thực Cookie `sessionid` + gửi `heartbeat` mỗi 10s trong 25s)

---

## 2. Kết quả Đo Thực tế (Baseline: `limits.cpu = 500m`)

| Chỉ số | Mức 1: Smoke (`10 VUs, 2 Play/s, 10 WS`) | Mức 2: Load (`50 VUs, 10 Play/s, 100 WS`) | Mức 3: Stress (`120 VUs, 20 Play/s, 300 WS`) |
|---|---|---|---|
| **Thời gian chạy** | 42.2s | 1m12.2s | 1m15.5s |
| **Tỷ lệ Check đạt** | **100.00%** (`649 / 649`) | **100.00%** (`2.544 / 2.544`) | **100.00%** (`3.200 / 3.200`) |
| **Lỗi HTTP (`http_req_failed`)** | **0.00%** (`0 / 643`) | **0.00%** (`0 / 2.348`) | **0.00%** (`0 / 2.604`) |
| **Thông lượng HTTP** | `643 req` (**15.24 RPS**) | `2.348 req` (**32.53 RPS**) | `2.604 req` (**34.51 RPS**) |
| **HTTP Latency `avg` / `med`** | `184.13 ms` / `212.06 ms` | `1.23 s` / `972.26 ms` | `3.49 s` / `3.25 s` |
| **HTTP Latency `p(95)` / `max`** | **`300.16 ms`** / `502.76 ms` | **`3.09 s`** / `3.83 s` | **`8.83 s`** / `11.25 s` |
| **`for-you` `p(95)`** | `295.52 ms` | `3.12 s` | `8.88 s` |
| **`song_play` `p(95)`** | `201.58 ms` | `3.07 s` | `9.06 s` |
| **Dropped iterations** | `0` | `12` | `217` *(chạm trần 60/60 VUs)* |
| **WebSocket Sessions (`101`)** | `10` (`0` lỗi) | `200` (`0` lỗi) | `600` (`0` lỗi) |
| **WS Connecting `p(95)`** | `331.24 ms` | `421.38 ms` | `1.50 s` |

### Quan sát tài nguyên trên VM1 khi chịu tải (`500m`)
- Toàn node VM1 mới dùng **`1065m` (`53%`) CPU** và **`2303Mi` (`68%`) RAM** (`1.7Gi` RAM available).
- `playmood-realtime`: **`7m` CPU / `90Mi` RAM** (rất nhẹ).
- 2 Pod `playmood-web`: **`415m` và `425m` CPU**, **`166Mi` và `139Mi` RAM** — chạm ngưỡng throttling `500m`, dẫn tới 1 Pod Web bị mất `Ready` (`READY 1/2`) do `readinessProbe` (`timeoutSeconds: 3`) vượt ngưỡng 3s.

---

## 3. Kết quả So sánh Sau Khi Kiểm thử Lần 2 (`summary-smoke-cpu700m.json` & `summary-load-cpu700m.json`)

| Chỉ số | Smoke (Lần 1 - 500m) | Smoke (Lần 2) | Load (Lần 1 - 500m) | Load (Lần 2) | Thay đổi ở Load |
|---|---|---|---|---|---|
| **Check đạt / Lỗi HTTP** | `100%` / `0.00%` | `100%` / `0.00%` | `100%` / `0.00%` | `100%` / `0.00%` | Giữ ổn định `0%` lỗi |
| **Thông lượng HTTP** | `15.24 RPS` | `14.79 RPS` | `32.53 RPS` (`2.348`) | **`33.02 RPS`** (`2.383`) | `+1.5%` |
| **HTTP `avg`** | `184.13 ms` | `215.01 ms` | `1.23 s` | **`1.19 s`** | `-3.3%` |
| **HTTP `p(90)`** | `276.48 ms` | `325.65 ms` | `2.79 s` | **`2.17 s`** | **`-22.2%`** |
| **HTTP `p(95)`** | `300.16 ms` | `382.03 ms` | `3.09 s` | **`2.51 s`** | **`-18.8%`** *(về dưới 3s)* |
| **HTTP `max`** | `502.76 ms` | `588.69 ms` | `3.83 s` | **`3.46 s`** | `-9.7%` |
| **`for-you` `p(95)`** | `295.52 ms` | `379.50 ms` | `3.12 s` | **`2.57 s`** | **`-17.6%`** |
| **`song_play` `p(95)`** | `201.58 ms` | `220.05 ms` | `3.07 s` | **`2.56 s`** | **`-16.6%`** |
| **Dropped iterations** | `0` | `0` | `12` | **`10`** | Giảm nhẹ hàng đợi |
| **WS Connecting `p(95)`** | `331.24 ms` | `447.03 ms` | `421.38 ms` | `472.02 ms` | Đạt chuẩn `< 1000ms` |

---

## 4. Kết luận & Đánh giá Kỹ thuật

1. **Khả năng chịu tải hiện tại của hệ thống:**
   - **Ngưỡng phản hồi mượt (`p(95) < 500 ms`):** **10–20 VUs đồng thời (~15–25 RPS)**.
   - **Điểm bão hòa (Saturation Point) tầng Web:** **`~32–34.5 RPS`**. Từ 50 VUs (`33.02 RPS`) lên 120 VUs (`34.51 RPS`), thông lượng gần như không tăng thêm trong khi độ trễ `p(95)` tăng vọt lên `8.83s`.
   - **Tầng Realtime WebSocket:** Chịu tải rất tốt — duy trì **300 kết nối WebSocket đồng thời** (`600` phiên trong 45s) với **`0%` lỗi** và chỉ tiêu tốn **`7m` CPU / `90Mi` RAM**.
   - **Độ tin cậy tổng thể:** **`0.00%` lỗi** xuyên suốt tất cả các lượt chạy Smoke, Load và Stress (`> 8.500` HTTP requests và `> 1.000` phiên WebSocket không gặp lỗi `5xx`).

2. **Ý nghĩa của kết quả so sánh `500m` vs `700m`:**
   - Việc nới CPU giúp **`p(90)` giảm `22.2%` (`2.79s -> 2.17s`)** và **`p(95)` giảm `18.8%` (`3.09s -> 2.51s`)** (đưa `p(95)` xuống dưới mốc `3s` của `readinessProbe`), giảm nguy cơ K3s đánh rớt Pod khi cao điểm.
   - Tuy nhiên, thông lượng tối đa mới chỉ nhích từ `32.53` lên `33.02 RPS` và `p(95) = 2.51s` vẫn cao hơn ngưỡng `500ms`. Điều này chứng minh **nút thắt chính ở 50 VUs không chỉ nằm ở CPU mà nằm ở số luồng xử lý đồng thời của Gunicorn (`8` threads) và việc chưa bật `CONN_MAX_AGE`** (mỗi HTTP request đều phải mở lại kết nối PostgreSQL tới VM3).

3. **Khuyến nghị nâng cấp tiếp theo (nếu cần tăng gấp 2–3 lần RPS):**
   1. Bật `'CONN_MAX_AGE': 60` trong `services/web/music_platform/settings/base.py` để giữ persistent connection tới PostgreSQL VM3.
   2. Tăng `GUNICORN_WORKERS=3` hoặc `--threads 4` (vì mỗi Pod mới ăn ~166Mi RAM trên giới hạn `512Mi`) và giữ `limits.cpu: 700m–900m` + `readinessProbe.timeoutSeconds: 5`.
   3. Trên VM2 (Recommender), tách `_load_and_fit()` ra chạy định kỳ thay vì re-train toàn bộ DB trên từng sự kiện nghe nhạc.
