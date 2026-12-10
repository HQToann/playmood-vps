# Kịch bản đánh giá chịu tải k6 cho PlayMood (4 VMs)

## 1. Cài đặt k6 trên Windows
```powershell
winget install k6 --source winget
```
*(Mở lại PowerShell sau khi cài để nhận lệnh `k6`.)*

## 2. Chạy các mức tải

Script tự động lấy CSRF token, tự tạo tài khoản test tạm (hoặc dùng `-e EMAIL=... -e PASSWORD=...` nếu muốn) và tự lấy `song_id` từ API trending.

### Mức 1: Smoke Test (kiểm tra nhanh 15 giây)
```powershell
k6 run -e BASE_URL=http://192.168.1.10 -e VUS=10 -e PLAY_RPS=2 -e WS_VUS=10 -e DURATION=15s tests\load\loadtest.js
```

### Mức 2: Load Test (tải trung bình 1 phút)
```powershell
k6 run -e BASE_URL=http://192.168.1.10 -e VUS=50 -e PLAY_RPS=10 -e WS_VUS=100 -e DURATION=1m tests\load\loadtest.js
```

### Mức 3: Stress Test (tìm ngưỡng giới hạn & xuất file JSON báo cáo)
```powershell
k6 run --summary-export=tests\load\summary-stress.json -e BASE_URL=http://192.168.1.10 -e VUS=150 -e PLAY_RPS=25 -e WS_VUS=300 -e DURATION=2m tests\load\loadtest.js
```

## 3. Lệnh theo dõi 4 VM trong lúc k6 đang chạy

- **VM1 (K3s Pods CPU/RAM):** `watch -n 2 kubectl top pods -n playmood`
- **VM2 (Recommender CPU/RAM):** `sudo docker stats playmood-recommender`
- **VM3 (Postgres connections & Redis):**
  ```bash
  sudo docker exec -e PGPASSWORD=123 playmood-postgres psql -U postgres -c "SELECT state, count(*) FROM pg_stat_activity GROUP BY state;"
  sudo docker stats playmood-postgres playmood-redis
  ```
- **VM4 (Kafka Consumer LAG của VM2):**
  ```bash
  watch -n 2 "sudo docker exec playmood-kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 --describe --group recommender-service"
  ```
