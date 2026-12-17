/*
 * CSE3069 - Bài 7: thêm lệnh "FAULTTEST <giây>" (tìm "BAI7") để THỬ ca "node đang khóa an toàn":
 *   đưa FSM vào LỖI và giữ LỖI trong <giây> (1..30) rồi tự về DỪNG như lỗi thật.
 *   Trong lúc LỖI, mọi lệnh ON (thủ công hay từ luật tự động) đều bị FSM từ chối.
 *   Ngoài lệnh này, firmware giữ nguyên Bài 6 — luật tự động KHÔNG cần sửa firmware.
 *
 * CSE3069 - Bài 6: thêm VÒNG LỆNH CÓ XÁC NHẬN (cmd_id + ack) vào firmware Bài 4.
 *
 * THAY ĐỔI SO VỚI BÀI 4 (tìm chữ "BAI6" trong file):
 *   - Lệnh qua MQTT dạng JSON: {"cmd_id":"...","cmd":"ON","exp":1766030000}
 *       exp = thời điểm hết hiệu lực (epoch giây UTC). Node đồng bộ giờ bằng NTP;
 *       lệnh hết hạn hoặc node chưa có giờ -> TỪ CHỐI (không thực thi lệnh cũ sau khi nối lại).
 *   - Sau khi FSM xử lý, node publish ack lên nhom01/node01/ack:
 *       {"cmd_id":"...","device_id":"node01","cmd":"ON","result":"ok|rejected","reason":"...",
 *        "duplicate":false,"state":"CHAY","ts":...}
 *   - cmd_id trùng (16 lệnh gần nhất): KHÔNG thực thi lại, KHÔNG đặt lại thời gian chạy,
 *     chỉ gửi lại ack cũ kèm "duplicate":true.
 *   - safetyTask xử lý MỖI CHU KỲ 1 LỆNH để biết chắc kết quả thuộc lệnh nào.
 *   - Lệnh chữ trần (Serial, hoặc MQTT không phải JSON) vẫn chạy như Bài 4 nhưng không có ack.
 *
 * ---------------- (phần mô tả gốc của Bài 4) ----------------
 * CSE3069 - Bài 4: Gửi dữ liệu qua MQTT (FreeRTOS: task + queue)
 * ESP32-DevKitC-32E + A4950 (cầu H) + bơm DC + DHT + (tuỳ chọn) cảm biến mưa
 *
 * ESP32 KHÔNG còn web server / WebSocket. Giao diện chạy trên laptop (thư mục dashboard/)
 * và nói chuyện với ESP32 chỉ qua MQTT.
 *
 * KIẾN TRÚC
 *   sensorTask (core 1, ưu tiên 2): đọc DHT/mưa mỗi 2 s -> cập nhật snapshot cho FSM
 *                                   -> đẩy bản ghi vào telemetryQ
 *   mqttTask   (core 0, ưu tiên 1): giữ kết nối broker; lấy bản ghi từ telemetryQ và publish;
 *                                   publish state (ngay khi đổi + mỗi 0.5 s) và log; nhận lệnh từ .../cmd.
 *                                   MỌI việc có thể bị treo do mạng đều nằm ở task này.
 *   safetyTask (core 1, ưu tiên 3): FSM bơm DỪNG/CHẠY/LỖI, chu kỳ 20 ms bằng vTaskDelayUntil,
 *                                   KHÔNG gọi hàm mạng, KHÔNG chờ vô hạn.
 *   loop()     (core 1, ưu tiên 1): chỉ đọc lệnh từ Serial.
 *
 *   Queue:
 *     telemetryQ : 10 bản ghi. Khi đầy -> BỎ BẢN GHI CŨ NHẤT, giữ bản mới (đếm qDropped).
 *     cmdQ       : 8 lệnh (Serial / MQTT -> safetyTask). Khi đầy -> bỏ lệnh mới + log.
 *
 * Topic:
 *   nhom01/node01/telemetry  (ESP32 -> broker)  số đo, mỗi 2 s
 *   nhom01/node01/state      (ESP32 -> broker)  trạng thái FSM + queue, ngay khi đổi + mỗi 0.5 s
 *   nhom01/node01/log        (ESP32 -> broker)  từng dòng log
 *   nhom01/node01/status     (LWT, retained)    online / offline
 *   nhom01/node01/cmd        (broker -> ESP32)  lệnh
 *
 * Lệnh (Serial 115200 hoặc topic cmd):
 *   ON | OFF | PWM <1-100> | STATUS | SLOW <ms>  (SLOW: làm chậm task MQTT để thử queue đầy)
 *   Lệnh khác khi đang CHAY -> LOI
 */

#include <Arduino.h>
#include <stdarg.h>
#include <WiFi.h>
#include <PubSubClient.h>
#include <DHT.h>
#include <time.h>           // BAI6: NTP / epoch

#include "secrets.h"    // WIFI_SSID, WIFI_PASS, MQTT_HOST, MQTT_PORT, MQTT_USER, MQTT_PASS

// ===================== KIỂU DỮ LIỆU (khai báo trước hàm đầu tiên) =====================
enum State { ST_STOP, ST_RUN, ST_FAULT };
enum OpResult { OP_NONE, OP_OK, OP_REJ };   // BAI6: kết quả xử lý 1 lệnh (phải khai báo trước hàm đầu tiên)

struct Telemetry {          // 1 bản ghi trong telemetryQ
  uint32_t ts;              // millis() lúc đọc
  uint32_t seq;             // số thứ tự bản tin (để phát hiện rớt khi đối chiếu log)
  float    temp, hum;
  int16_t  rain;            // < 0 = không có cảm biến -> null
  bool     valid;
  uint8_t  state;           // trạng thái FSM lúc đọc
};

struct Cmd {                // 1 lệnh trong cmdQ
  char text[40];
  bool bad;                 // true = đầu vào rác/quá dài
  char id[40];              // BAI6: cmd_id ("" = lệnh không cần ack, vd. từ Serial)
  uint32_t exp;             // BAI6: hết hiệu lực (epoch giây), 0 = không kiểm
};

// BAI6: kết quả gửi về qua topic ack
struct Ack {
  char id[40];
  char cmd[24];
  bool ok;
  bool dup;
  char reason[48];
  uint8_t state;
};

struct SensorSnap { bool valid; float t, h; };

// ===================== CẤU HÌNH =====================
constexpr uint32_t WIFI_TIMEOUT_MS = 10000;

const char* DEVICE_ID       = "node01";
const char* TOPIC_TELEMETRY = "nhom01/node01/telemetry";
const char* TOPIC_STATE     = "nhom01/node01/state";
const char* TOPIC_LOG       = "nhom01/node01/log";
const char* TOPIC_STATUS    = "nhom01/node01/status";
const char* TOPIC_CMD       = "nhom01/node01/cmd";
const char* TOPIC_ACK       = "nhom01/node01/ack";   // BAI6

constexpr uint8_t  PIN_PUMP_IN1 = 23;      // PWM
constexpr uint8_t  PIN_PUMP_IN2 = 22;      // luôn LOW
constexpr uint8_t  PIN_DHT      = 14;
constexpr int8_t   PIN_RAIN     = -1;      // ĐIỀN chân ADC cảm biến mưa; -1 = chưa gắn -> "rain": null
#define DHTTYPE DHT22

constexpr uint32_t MAX_RUN_MS       = 20000;
constexpr uint32_t FAULT_HOLD_MS    = 3000;
constexpr uint32_t COOLDOWN_MS      = 5000;
constexpr uint32_t SENSOR_PERIOD_MS = 2000;    // = chu kỳ gửi MQTT (DHT cần >= 2 s)
constexpr uint32_t SAFETY_PERIOD_MS = 20;      // chu kỳ kiểm tra an toàn, độc lập MQTT
constexpr uint32_t HEARTBEAT_MS     = 2000;    // log nhịp task an toàn
constexpr uint32_t STATE_PERIOD_MS  = 500;     // publish state định kỳ (ngoài ra publish ngay khi đổi trạng thái)
constexpr uint32_t MQTT_RETRY_MS    = 3000;

constexpr uint32_t PWM_FREQ_HZ      = 20000;
constexpr uint8_t  PWM_BITS         = 8;
constexpr uint8_t  DEFAULT_DUTY_PCT = 90;

constexpr int TELEMETRY_Q_LEN = 10;
constexpr int CMD_Q_LEN       = 8;
constexpr uint32_t MQTT_SLOW_MAX_MS = 8000;    // < keepalive (10 s) để không rớt kết nối khi thử tải

// ===================== BIẾN TOÀN CỤC =====================
const char* stateName(State s) {
  return s == ST_STOP ? "DUNG" : (s == ST_RUN ? "CHAY" : "LOI");
}

// --- Chỉ safetyTask ghi các biến này ---
volatile State   state = ST_STOP;
volatile uint32_t stateSince = 0;
volatile uint32_t lastRunEndMs = 0;
volatile uint8_t dutyPct = DEFAULT_DUTY_PCT;
volatile uint32_t stateEvt = 0;   // tăng mỗi khi FSM/duty đổi -> mqttTask publish state NGAY
bool evStart = false, evStop = false, evBadInput = false;
uint32_t evTestFaultMs = 0;                  // BAI7: >0 = yêu cầu vào LỖI thử nghiệm
uint32_t faultHoldMs = FAULT_HOLD_MS;        // BAI7: thời gian giữ LỖI hiện tại

// --- Snapshot cảm biến: sensorTask ghi, safetyTask/mqttTask đọc (spinlock) ---
portMUX_TYPE sensMux = portMUX_INITIALIZER_UNLOCKED;
SensorSnap snap = { false, NAN, NAN };

// --- Queue / thống kê ---
QueueHandle_t telemetryQ = nullptr;
QueueHandle_t cmdQ = nullptr;
QueueHandle_t ackQ = nullptr;                 // BAI6: safetyTask -> mqttTask

// BAI6: kết quả của lệnh đang xử lý trong chu kỳ hiện tại (chỉ safetyTask dùng)
OpResult opResult = OP_NONE;
char opReason[48] = "";
void setOp(OpResult r, const char* reason) { opResult = r; strlcpy(opReason, reason, sizeof opReason); }

// BAI6: nhớ 16 cmd_id gần nhất + kết quả, để không thực thi lại lệnh trùng
constexpr int SEEN_N = 16;
struct Seen { char id[40]; bool ok; char reason[48]; };
Seen seen[SEEN_N];
int seenNext = 0;

// BAI6: giờ thật (epoch UTC) từ NTP; 0 = chưa đồng bộ
uint32_t nowEpoch() {
  time_t t = time(nullptr);
  return t > 1700000000 ? (uint32_t)t : 0;
}
volatile uint32_t qSent = 0, qDropped = 0, qPubFail = 0, safetyBeats = 0;
volatile uint32_t mqttExtraDelayMs = 0;       // lệnh SLOW
volatile bool     mqttUp = false;

DHT dht(PIN_DHT, DHTTYPE);
WiFiClient   netClient;
PubSubClient mqtt(netClient);

// --- Log: nhiều task ghi (có mutex), mqttTask đọc và publish ---
constexpr int LOG_LINES = 80;
constexpr int LOG_LEN   = 128;
char logRing[LOG_LINES][LOG_LEN];
volatile uint32_t logTotal = 0;     // tổng số dòng đã ghi
uint32_t mqttLogSeq = 0;            // số dòng đã publish (chỉ mqttTask dùng)
SemaphoreHandle_t logMux = nullptr;

void logMsg(const char* fmt, ...) {
  char body[100];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(body, sizeof body, fmt, ap);
  va_end(ap);
  char line[LOG_LEN];
  snprintf(line, sizeof line, "[%lu] %s", (unsigned long)millis(), body);
  if (xSemaphoreTake(logMux, pdMS_TO_TICKS(50)) != pdTRUE) return;   // không chờ vô hạn
  Serial.println(line);
  strlcpy(logRing[logTotal % LOG_LINES], line, LOG_LEN);
  logTotal = logTotal + 1;
  xSemaphoreGive(logMux);
}

// Chỉ gọi từ mqttTask khi đang kết nối: publish các dòng log mới
void flushLogToMqtt() {
  for (int n = 0; n < 6; n++) {
    char line[LOG_LEN];
    bool has;
    if (xSemaphoreTake(logMux, pdMS_TO_TICKS(50)) != pdTRUE) return;
    if (logTotal - mqttLogSeq > (uint32_t)LOG_LINES) mqttLogSeq = logTotal - LOG_LINES;  // tụt quá xa -> nhảy
    has = (mqttLogSeq != logTotal);
    if (has) { strlcpy(line, logRing[mqttLogSeq % LOG_LINES], LOG_LEN); mqttLogSeq++; }
    xSemaphoreGive(logMux);
    if (!has) break;
    mqtt.publish(TOPIC_LOG, line);
  }
}

// ===================== GỬI LỆNH VÀO cmdQ (không chặn) =====================
void submitCommandId(const char* text, bool bad, const char* id, uint32_t exp) {   // BAI6: có cmd_id
  Cmd c;
  memset(&c, 0, sizeof c);
  strlcpy(c.text, text, sizeof c.text);
  c.bad = bad;
  strlcpy(c.id, id, sizeof c.id);   // BAI6
  c.exp = exp;
  if (xQueueSend(cmdQ, &c, 0) != pdTRUE) logMsg("LOI: hang doi lenh day, bo lenh");
}

void submitCommand(const char* text, bool bad) {      // lệnh không có cmd_id (như Bài 4)
  submitCommandId(text, bad, "", 0);
}

// ===================== ĐIỀU KHIỂN TẢI (chỉ safetyTask / setup) =====================
void pumpOff() {
  ledcWrite(PIN_PUMP_IN1, 0);
  digitalWrite(PIN_PUMP_IN2, LOW);
}

void pumpOn() {
  digitalWrite(PIN_PUMP_IN2, LOW);
  ledcWrite(PIN_PUMP_IN1, (uint32_t)dutyPct * ((1u << PWM_BITS) - 1) / 100);
}

// ===================== FSM =====================
void enterStop(const char* reason) {
  pumpOff();
  state = ST_STOP;
  stateSince = millis();
  lastRunEndMs = stateSince;
  stateEvt = stateEvt + 1;
  logMsg("-> DUNG (%s)", reason);
}

void enterFault(const char* reason) {
  pumpOff();
  state = ST_FAULT;
  stateSince = millis();
  stateEvt = stateEvt + 1;
  logMsg("-> LOI (%s)", reason);
}

void enterRun() {
  state = ST_RUN;
  stateSince = millis();
  pumpOn();
  stateEvt = stateEvt + 1;
  logMsg("-> CHAY (duty=%u%%, toi da %lu s)", dutyPct, (unsigned long)(MAX_RUN_MS / 1000));
}

void updateState() {
  uint32_t now = millis();
  bool sv;
  portENTER_CRITICAL(&sensMux); sv = snap.valid; portEXIT_CRITICAL(&sensMux);

  if (evTestFaultMs) {                                   // BAI7: giả lập khóa an toàn
    enterFault("thu nghiem khoa an toan");
    faultHoldMs = evTestFaultMs;
  }

  switch (state) {
    case ST_RUN:
      if (evStart) {
        logMsg("TU CHOI: dang CHAY, khong gia han thoi gian");
        setOp(OP_REJ, "dang CHAY, khong gia han");                   // BAI6
      }
      if (evBadInput)                           enterFault("lenh sai dinh dang");
      else if (!sv)                             enterFault("cam bien NaN");
      else if (now - stateSince >= MAX_RUN_MS) enterStop("het gio");
      else if (evStop) { enterStop("lenh OFF"); setOp(OP_OK, "da tat bom"); }   // BAI6
      break;

    case ST_STOP:
      if (evStart) {
        uint32_t since = now - lastRunEndMs;
        if (lastRunEndMs != 0 && since < COOLDOWN_MS) {
          logMsg("TU CHOI: dang cooldown, con %lu ms", (unsigned long)(COOLDOWN_MS - since));
          setOp(OP_REJ, "dang cooldown");                            // BAI6
        } else if (!sv) {
          logMsg("TU CHOI: cam bien chua hop le, khong bat tai");
          setOp(OP_REJ, "cam bien khong hop le");                    // BAI6
        } else {
          enterRun();
          setOp(OP_OK, "da bat bom");                                // BAI6
        }
      }
      break;

    case ST_FAULT:
      if (evStart) {
        logMsg("TU CHOI: dang LOI, con %lu ms moi ve DUNG",
               (unsigned long)(faultHoldMs - (now - stateSince)));
        setOp(OP_REJ, "dang LOI");                                   // BAI6
      }
      if (now - stateSince >= faultHoldMs) { enterStop("het loi, ve trang thai an toan"); faultHoldMs = FAULT_HOLD_MS; }
      break;
  }

  if (state != ST_RUN) pumpOff();           // phòng thủ
  // BAI6: OFF khi bơm vốn đã tắt (DUNG/LOI, hoặc vừa dừng vì lý do khác cùng chu kỳ) = đầu ra đã TẮT -> ok
  if (evStop && opResult == OP_NONE && state != ST_RUN) setOp(OP_OK, "bom dang tat");
  if (evStart && opResult == OP_NONE) setOp(OP_REJ, "khong bat duoc");
  evStart = evStop = evBadInput = false;
  evTestFaultMs = 0;
}

// ===================== XỬ LÝ LỆNH (chạy trong safetyTask) =====================
void applyCommand(const Cmd& c) {
  if (c.bad) { logMsg("LOI: dau vao qua dai/rac"); evBadInput = true; setOp(OP_REJ, "dau vao rac"); return; }
  String cmd(c.text);
  cmd.trim();
  cmd.toUpperCase();
  if (cmd.length() == 0) { setOp(OP_REJ, "lenh rong"); return; }
  logMsg("CMD: %s%s%s", cmd.c_str(), c.id[0] ? " id=" : "", c.id);

  if (cmd == "ON") {
    evStart = true;                       // kết quả do FSM quyết định trong updateState()
  } else if (cmd == "OFF") {
    evStop = true;
  } else if (cmd == "STATUS") {
    logMsg("STATE=%s duty=%u%% mqtt=%d queue=%u/%d sent=%lu drop=%lu pubfail=%lu",
           stateName(state), dutyPct, mqttUp ? 1 : 0,
           (unsigned)uxQueueMessagesWaiting(telemetryQ), TELEMETRY_Q_LEN,
           (unsigned long)qSent, (unsigned long)qDropped, (unsigned long)qPubFail);
    setOp(OP_OK, "status");
  } else if (cmd.startsWith("FAULTTEST ")) {           // BAI7
    long v = cmd.substring(10).toInt();
    if (v >= 1 && v <= 30) {
      evTestFaultMs = (uint32_t)v * 1000;
      logMsg("THU NGHIEM: vao LOI %ld s", v);
      setOp(OP_OK, "vao LOI thu nghiem");
    } else {
      setOp(OP_REJ, "FAULTTEST phai 1-30 s");
    }
  } else if (cmd.startsWith("SLOW ")) {
    long v = cmd.substring(5).toInt();
    if (v < 0) v = 0;
    if (v > (long)MQTT_SLOW_MAX_MS) v = MQTT_SLOW_MAX_MS;
    mqttExtraDelayMs = (uint32_t)v;
    logMsg("THU TAI: task MQTT cham them %ld ms moi vong", v);
    setOp(OP_OK, "slow");
  } else if (cmd.startsWith("PWM ")) {
    int v = cmd.substring(4).toInt();
    if (v >= 1 && v <= 100) {
      dutyPct = v;
      stateEvt = stateEvt + 1;
      logMsg("Duty = %u%%", dutyPct);
      if (state == ST_RUN) pumpOn();
      setOp(OP_OK, "da doi duty");
    } else {
      logMsg("LOI: PWM phai tu 1 den 100");
      evBadInput = true;
      setOp(OP_REJ, "PWM ngoai 1-100");
    }
  } else {
    logMsg("LOI: lenh khong hop le");
    evBadInput = true;
    setOp(OP_REJ, "lenh khong hop le");
  }
}

// BAI6: kiểm cmd_id trùng / hết hạn TRƯỚC khi thực thi. Trả true nếu được phép thực thi.
bool admitCommand(const Cmd& c, bool& dup) {
  dup = false;
  if (!c.id[0]) return true;                           // lệnh không có id (Serial): như Bài 4
  for (int i = 0; i < SEEN_N; i++) {
    if (seen[i].id[0] && strcmp(seen[i].id, c.id) == 0) {
      dup = true;
      setOp(seen[i].ok ? OP_OK : OP_REJ, seen[i].reason);   // trả lại kết quả cũ, KHÔNG thực thi lại
      logMsg("TRUNG cmd_id=%s: khong thuc thi lai", c.id);
      return false;
    }
  }
  if (c.exp) {
    uint32_t now = nowEpoch();
    if (now == 0)      { setOp(OP_REJ, "node chua dong bo gio"); logMsg("TU CHOI %s: chua co gio NTP", c.id); return false; }
    if (now > c.exp)   { setOp(OP_REJ, "lenh het han");          logMsg("TU CHOI %s: het han (%lu > %lu)", c.id,
                                                                        (unsigned long)now, (unsigned long)c.exp); return false; }
  }
  return true;
}

// BAI6: ghi nhớ kết quả + đẩy ack sang mqttTask
void finishCommand(const Cmd& c, bool dup) {
  if (!c.id[0]) return;
  if (opResult == OP_NONE) setOp(OP_REJ, "khong xu ly");
  if (!dup) {
    Seen& s = seen[seenNext];
    strlcpy(s.id, c.id, sizeof s.id);
    s.ok = (opResult == OP_OK);
    strlcpy(s.reason, opReason, sizeof s.reason);
    seenNext = (seenNext + 1) % SEEN_N;
  }
  Ack a;
  memset(&a, 0, sizeof a);
  strlcpy(a.id, c.id, sizeof a.id);
  strlcpy(a.cmd, c.text, sizeof a.cmd);
  a.ok = (opResult == OP_OK);
  a.dup = dup;
  strlcpy(a.reason, opReason, sizeof a.reason);
  a.state = (uint8_t)state;
  if (xQueueSend(ackQ, &a, 0) != pdTRUE) logMsg("LOI: hang doi ack day, mat ack %s", c.id);
  logMsg("ACK %s: %s (%s)%s", c.id, a.ok ? "ok" : "rejected", a.reason, dup ? " [trung]" : "");
}

// ===================== TASK AN TOÀN =====================
// Không có hàm mạng, không chờ vô hạn: chu kỳ cố định 20 ms bằng vTaskDelayUntil.
void safetyTask(void*) {
  TickType_t last = xTaskGetTickCount();
  uint32_t lastHb = 0;
  for (;;) {
    // BAI6: MỖI CHU KỲ 1 LỆNH (20 ms), để kết quả FSM gắn đúng với cmd_id của lệnh đó
    Cmd c;
    bool have = (xQueueReceive(cmdQ, &c, 0) == pdTRUE);   // timeout 0 = không chờ
    bool dup = false;
    opResult = OP_NONE; opReason[0] = 0;
    if (have && admitCommand(c, dup)) applyCommand(c);
    updateState();
    if (have) finishCommand(c, dup);
    safetyBeats = safetyBeats + 1;

    uint32_t now = millis();
    if (now - lastHb >= HEARTBEAT_MS) {
      lastHb = now;
      logMsg("HB: safety beat=%lu state=%s mqtt=%s queue=%u/%d drop=%lu",
             (unsigned long)safetyBeats, stateName(state), mqttUp ? "UP" : "DOWN",
             (unsigned)uxQueueMessagesWaiting(telemetryQ), TELEMETRY_Q_LEN,
             (unsigned long)qDropped);
    }
    vTaskDelayUntil(&last, pdMS_TO_TICKS(SAFETY_PERIOD_MS));
  }
}

// ===================== TASK CẢM BIẾN =====================
// Chính sách khi queue đầy: BỎ BẢN GHI CŨ NHẤT, giữ bản mới (dữ liệu mới có giá trị hơn).
void enqueueTelemetry(const Telemetry& r) {
  if (xQueueSend(telemetryQ, &r, 0) == pdTRUE) return;
  Telemetry old;
  xQueueReceive(telemetryQ, &old, 0);              // bỏ bản cũ nhất
  qDropped = qDropped + 1;
  logMsg("DROP: queue day, bo ban ghi seq=%lu (cu nhat)", (unsigned long)old.seq);
  if (xQueueSend(telemetryQ, &r, 0) != pdTRUE) qDropped = qDropped + 1;
}

void sensorTask(void*) {
  uint32_t seq = 0;
  TickType_t last = xTaskGetTickCount();
  for (;;) {
    float h = dht.readHumidity();
    float t = dht.readTemperature();
    bool ok = !(isnan(h) || isnan(t));

    portENTER_CRITICAL(&sensMux);
    snap.valid = ok;
    if (ok) { snap.t = t; snap.h = h; }
    portEXIT_CRITICAL(&sensMux);

    if (ok) logMsg("DHT: T=%.1fC H=%.1f%%", t, h);
    else    logMsg("DHT: NaN (cam bien loi/rut day)");

    Telemetry r;
    memset(&r, 0, sizeof r);
    r.ts = millis();
    r.seq = ++seq;
    r.valid = ok;
    r.temp = ok ? t : 0;
    r.hum  = ok ? h : 0;
    r.rain = (PIN_RAIN >= 0) ? (int16_t)analogRead(PIN_RAIN) : -1;
    r.state = (uint8_t)state;
    enqueueTelemetry(r);

    vTaskDelayUntil(&last, pdMS_TO_TICKS(SENSOR_PERIOD_MS));
  }
}

// ===================== TASK MQTT =====================
// Giá trị thiếu = null (phân biệt với 0 hợp lệ)
int buildPayload(char* o, size_t n, const Telemetry& r) {
  char tb[16], hb[16], rb[16];
  if (r.valid) { snprintf(tb, sizeof tb, "%.1f", r.temp); snprintf(hb, sizeof hb, "%.1f", r.hum); }
  else         { strcpy(tb, "null"); strcpy(hb, "null"); }
  if (r.rain >= 0) snprintf(rb, sizeof rb, "%d", r.rain); else strcpy(rb, "null");
  return snprintf(o, n,
    "{\"device_id\":\"%s\",\"ts\":%lu,\"seq\":%lu,\"temp\":%s,\"hum\":%s,\"rain\":%s,"
    "\"unit\":\"C\",\"valid\":%s,\"state\":\"%s\"}",
    DEVICE_ID, (unsigned long)r.ts, (unsigned long)r.seq, tb, hb, rb,
    r.valid ? "true" : "false", stateName((State)r.state));
}

// Trạng thái FSM + queue cho dashboard
void publishState() {
  uint32_t now = millis();
  State st = state;
  uint32_t rem = 0;
  if (st == ST_RUN) {
    uint32_t el = now - stateSince;
    rem = el >= MAX_RUN_MS ? 0 : MAX_RUN_MS - el;
  }
  uint32_t cd = 0;
  uint32_t lre = lastRunEndMs;
  if (st == ST_STOP && lre != 0 && now - lre < COOLDOWN_MS) cd = COOLDOWN_MS - (now - lre);

  SensorSnap s;
  portENTER_CRITICAL(&sensMux); s = snap; portEXIT_CRITICAL(&sensMux);

  char buf[420];
  snprintf(buf, sizeof buf,
    "{\"st\":%d,\"duty\":%u,\"rem\":%lu,\"max\":%lu,\"cd\":%lu,\"cdmax\":%lu,"
    "\"sv\":%d,\"t\":%.1f,\"h\":%.1f,\"up\":%lu,\"rssi\":%d,"
    "\"qn\":%u,\"qmax\":%d,\"qsent\":%lu,\"qdrop\":%lu,\"slow\":%lu,\"beat\":%lu}",
    (int)st, (unsigned)dutyPct, (unsigned long)rem, (unsigned long)MAX_RUN_MS,
    (unsigned long)cd, (unsigned long)COOLDOWN_MS,
    s.valid ? 1 : 0, s.valid ? s.t : 0.0f, s.valid ? s.h : 0.0f,
    (unsigned long)now, (int)WiFi.RSSI(),
    (unsigned)uxQueueMessagesWaiting(telemetryQ), TELEMETRY_Q_LEN,
    (unsigned long)qSent, (unsigned long)qDropped,
    (unsigned long)mqttExtraDelayMs, (unsigned long)safetyBeats);
  mqtt.publish(TOPIC_STATE, buf);
}

// BAI6: lấy giá trị của "key" trong JSON phẳng đơn giản (chuỗi hoặc số). Trả false nếu không có.
bool jsonField(const char* js, const char* key, char* out, size_t n) {
  char pat[24];
  snprintf(pat, sizeof pat, "\"%s\"", key);
  const char* p = strstr(js, pat);
  if (!p) return false;
  p = strchr(p + strlen(pat), ':');
  if (!p) return false;
  p++;
  while (*p == ' ') p++;
  size_t i = 0;
  if (*p == '"') {
    p++;
    while (*p && *p != '"' && i + 1 < n) out[i++] = *p++;
    if (*p != '"') return false;                    // chuỗi quá dài / không đóng
  } else {
    while (*p && *p != ',' && *p != '}' && *p != ' ' && i + 1 < n) out[i++] = *p++;
  }
  out[i] = 0;
  return i > 0;
}

void publishAck(const Ack& a) {      // BAI6: chỉ gọi từ mqttTask
  char buf[300];
  snprintf(buf, sizeof buf,
    "{\"cmd_id\":\"%s\",\"device_id\":\"%s\",\"cmd\":\"%s\",\"result\":\"%s\",\"reason\":\"%s\","
    "\"duplicate\":%s,\"state\":\"%s\",\"ts\":%lu}",
    a.id, DEVICE_ID, a.cmd, a.ok ? "ok" : "rejected", a.reason,
    a.dup ? "true" : "false", stateName((State)a.state), (unsigned long)nowEpoch());
  mqtt.publish(TOPIC_ACK, buf);
}

void mqttCallback(char* topic, byte* payload, unsigned int len) {
  char buf[256];
  if (len >= sizeof buf) { submitCommand("", true); return; }
  memcpy(buf, payload, len);
  buf[len] = 0;
  if (buf[0] == '{') {                // BAI6: lệnh JSON có cmd_id
    char id[40], cmd[40], exps[16];
    if (!jsonField(buf, "cmd_id", id, sizeof id)) { logMsg("LOI: lenh JSON thieu cmd_id, bo qua"); return; }
    if (!jsonField(buf, "cmd", cmd, sizeof cmd)) cmd[0] = 0;   // -> bị từ chối, vẫn có ack
    uint32_t exp = jsonField(buf, "exp", exps, sizeof exps) ? (uint32_t)strtoul(exps, nullptr, 10) : 0;
    submitCommandId(cmd, false, id, exp);
    return;
  }
  submitCommand(buf, false);          // lệnh chữ trần như Bài 4 (không có ack)
}

void mqttTask(void*) {
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(mqttCallback);
  mqtt.setBufferSize(512);
  mqtt.setKeepAlive(10);
  mqtt.setSocketTimeout(3);
  uint32_t lastTry = 0, lastState = 0, seenEvt = 0;

  for (;;) {
    if (WiFi.status() != WL_CONNECTED) {
      mqttUp = false;
      vTaskDelay(pdMS_TO_TICKS(500));
      continue;
    }

    if (!mqtt.connected()) {
      if (mqttUp) { mqttUp = false; logMsg("MQTT: mat ket noi (state=%d)", mqtt.state()); }
      if (millis() - lastTry >= MQTT_RETRY_MS) {
        lastTry = millis();
        logMsg("MQTT: dang ket noi %s:%d ...", MQTT_HOST, MQTT_PORT);
        String cid = String("esp32-") + DEVICE_ID + "-" + String((uint32_t)ESP.getEfuseMac(), HEX);
        // Có thể treo vài giây nếu mất mạng — chỉ treo task này, safetyTask vẫn chạy
        if (mqtt.connect(cid.c_str(), MQTT_USER, MQTT_PASS, TOPIC_STATUS, 1, true, "offline")) {
          netClient.setNoDelay(true);   // tắt Nagle (gọi SAU khi socket đã mở): gói nhỏ đi ngay
          mqtt.publish(TOPIC_STATUS, "online", true);
          mqtt.subscribe(TOPIC_CMD, 1);
          mqttUp = true;
          logMsg("MQTT: da ket noi, sub %s", TOPIC_CMD);
        } else {
          logMsg("MQTT: ket noi that bai, state=%d", mqtt.state());
        }
      }
      vTaskDelay(pdMS_TO_TICKS(100));
      continue;
    }

    mqtt.loop();
    { Ack a; while (xQueueReceive(ackQ, &a, 0) == pdTRUE) publishAck(a); }   // BAI6: ack ưu tiên trước log
    flushLogToMqtt();
    if (stateEvt != seenEvt || millis() - lastState >= STATE_PERIOD_MS) {
      seenEvt = stateEvt; lastState = millis(); publishState();
    }

    Telemetry r;
    if (xQueueReceive(telemetryQ, &r, 0) == pdTRUE) {
      char buf[256];
      buildPayload(buf, sizeof buf, r);
      if (mqtt.publish(TOPIC_TELEMETRY, buf)) {
        qSent = qSent + 1;
      } else {
        qPubFail = qPubFail + 1;
        if (xQueueSendToFront(telemetryQ, &r, 0) != pdTRUE) qDropped = qDropped + 1;  // giữ lại để gửi sau
      }
    }

    // THU TAI: delay dài giả lập bên gửi chậm hơn bên đọc
    vTaskDelay(pdMS_TO_TICKS(mqttExtraDelayMs ? mqttExtraDelayMs : 20));
  }
}

// ===================== SERIAL =====================
void pollSerial() {
  static String buf;
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      if (buf.length()) submitCommand(buf.c_str(), false);
      buf = "";
    } else if (buf.length() < 32) {
      buf += c;
    } else {
      buf = "";
      submitCommand("", true);
    }
  }
}

// ===================== WIFI =====================
void startWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);              // tắt modem-sleep để nhận/gửi không bị trễ
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("Ket noi WiFi '%s'", WIFI_SSID);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < WIFI_TIMEOUT_MS) {
    delay(250);
    Serial.print('.');
  }
  Serial.println();
  // BAI6: lấy giờ thật qua NTP (UTC). Chạy nền, tự đồng bộ lại; chưa có giờ thì lệnh có "exp" bị từ chối.
  configTime(0, 0, "pool.ntp.org", "time.google.com");
  if (WiFi.status() == WL_CONNECTED)
    Serial.printf("WiFi OK, IP ESP32: %s\n", WiFi.localIP().toString().c_str());
  else
    Serial.println("WiFi chua ket noi duoc - se tu thu lai; bom van an toan, FSM van chay.");
}

// ===================== SETUP / LOOP =====================
void setup() {
  // 1. Đưa tải về trạng thái an toàn trước tiên
  pinMode(PIN_PUMP_IN1, OUTPUT);
  pinMode(PIN_PUMP_IN2, OUTPUT);
  digitalWrite(PIN_PUMP_IN1, LOW);
  digitalWrite(PIN_PUMP_IN2, LOW);

  Serial.begin(115200);
  delay(300);
  Serial.println("\n=== TH07: Bom an toan + lenh co ack + FAULTTEST (FreeRTOS) ===");

  // 2. Tài nguyên FreeRTOS (tạo trước khi có task nào gọi logMsg)
  logMux     = xSemaphoreCreateMutex();
  telemetryQ = xQueueCreate(TELEMETRY_Q_LEN, sizeof(Telemetry));
  cmdQ       = xQueueCreate(CMD_Q_LEN, sizeof(Cmd));
  ackQ       = xQueueCreate(8, sizeof(Ack));        // BAI6

  // 3. PWM + cảm biến
  ledcAttach(PIN_PUMP_IN1, PWM_FREQ_HZ, PWM_BITS);
  pumpOff();
  dht.begin();
  if (PIN_RAIN >= 0) pinMode(PIN_RAIN, INPUT);

  // 4. WiFi (bơm đã tắt nên chờ WiFi là an toàn)
  startWifi();

  stateSince = millis();
  logMsg("San sang. Trang thai: %s, bom TAT. Gioi han chay: %lu s",
         stateName(state), (unsigned long)(MAX_RUN_MS / 1000));
  logMsg("Lenh: ON | OFF | PWM <1-100> | STATUS | SLOW <ms>");

  // 5. Tạo task. xTaskCreatePinnedToCore = xTaskCreate + chỉ định lõi (stack tính bằng byte)
  xTaskCreatePinnedToCore(safetyTask, "safety", 4096, nullptr, 3, nullptr, 1);
  xTaskCreatePinnedToCore(sensorTask, "sensor", 4096, nullptr, 2, nullptr, 1);
  xTaskCreatePinnedToCore(mqttTask,   "mqtt",   6144, nullptr, 1, nullptr, 0);
}

void loop() {   // chỉ còn đọc lệnh Serial
  pollSerial();
  delay(5);
}
