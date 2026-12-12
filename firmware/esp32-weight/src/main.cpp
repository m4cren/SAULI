#include <Arduino.h>
#include <ArduinoJson.h>
#include <Preferences.h>
#include <math.h>
#include "lighting_policy.h"

#ifndef SAULI_VERBOSE_DIAGNOSTICS
#define SAULI_VERBOSE_DIAGNOSTICS 1
#endif

// ESP32-S3 GPIO numbers. This board is one controller for 8 pocket and 4 medium slots.
constexpr uint8_t DATA_PIN = 1, CLOCK_PIN = 2, LATCH_PIN = 21, HX_CLOCK_PIN = 47;
constexpr uint8_t UART_RX = 44, UART_TX = 43;
constexpr uint32_t BAUD = 115200, SENSOR_TIMEOUT_MS = 3000;
// HX711: send fresh readings about 3x/second for faster placement, lifting and
// wrong-item restoration without saturating the 115200-baud UART.
#if defined(SAULI_SENSOR_MODE_HX711)
constexpr uint32_t TELEMETRY_MS = 350;
#else
// The legacy switch build retains its 1-second cadence.
constexpr uint32_t TELEMETRY_MS = 1000;
#endif
constexpr uint32_t DOOR_STATE_TIMEOUT_MS = 7000;
constexpr uint16_t MAX_LINE = 4096;
// Calibration is for change sensitivity and debug only; logical occupancy is
// decided by the Pi during an authorized workflow, never by boot-tared zero.
constexpr uint8_t BOOT_TARE_SAMPLES = 6;
#if defined(SAULI_HX711_BENCH_CALIBRATION)
// Debug-display fallback only: the 1 kg prototype used roughly 1002 counts/g.
// This is NOT a sensor-specific calibration; actual grams can differ greatly.
// Do not allow these estimates to authorize deposit/retrieval workflows.
constexpr float BENCH_ESTIMATED_COUNTS_PER_GRAM = 1002.0f;
#endif
constexpr int32_t BOOT_TARE_RAW_SPREAD_MAX = 4000;
#ifndef SAULI_HX711_ENABLED_MASK
#define SAULI_HX711_ENABLED_MASK 0x0FFF
#endif
constexpr uint16_t HX711_ENABLED_MASK = SAULI_HX711_ENABLED_MASK;
constexpr uint32_t DEBOUNCE_MS = 60;
constexpr uint32_t GUIDANCE_TIMEOUT_MS = 15000;
#ifdef SAULI_SENSOR_MODE_HX711
constexpr bool SWITCH_MODE = false;
#else
constexpr bool SWITCH_MODE = true;
#endif
const char *const MODE_NAMES[] = {"OFF", "STEADY_ON", "NORMAL_BLINK", "SOS_BLINK"};
const char *const CODES[12] = {"P-01","P-02","P-03","P-04","P-05","P-06","P-07","P-08",
                               "M-01","M-02","M-03","M-04"};
const uint8_t DOUT_PINS[12] = {40,18,17,15,7,6,5,9,14,13,12,11};

struct Sensor {
  bool ready = false, calibrated = false, present = false;
  bool hasRaw = false, tareReady = false;
  int32_t raw = 0, tare = 0, tareMin = INT32_MAX, tareMax = INT32_MIN;
  int64_t tareSum = 0;
  uint8_t tareSamples = 0;
  float countsPerGram = NAN, filtered = NAN;
  uint8_t pending = 0;
  uint32_t lastReady = 0;
  const char *fault = "waiting";
};
Sensor sensors[12];
Preferences prefs;
bool lightCommands[12] = {};
LightMode lightModes[12] = {};
DoorState pocketDoor = DOOR_UNKNOWN, mediumDoor = DOOR_UNKNOWN;
uint32_t lastDoorStateAt = 0;
bool doorStateArmed = false;
bool rawSwitch[12] = {}, stableSwitch[12] = {};
uint32_t rawChangedAt[12] = {};
uint16_t lastLightMask = 0xffff;
uint32_t lastMaskLogAt = 0;
uint32_t lastGuidanceAt = 0;
bool guidanceArmed = false;
uint32_t bootId = 0, eventSeq = 0;
char lineBuffer[MAX_LINE + 1];
char usbBuffer[96];
uint8_t usbLength = 0;
uint16_t lineLength = 0;
bool discardLine = false;
uint32_t seqNo = 0, lastTelemetry = 0;
String recentIds[8];
uint8_t recentIndex = 0;
struct PendingEvent {
  bool active = false, present = false;
  uint8_t slot = 0;
  uint32_t sequence = 0, lastSent = 0;
  String id, kind;
};
PendingEvent pendingEvents[48];

void sendDoc(JsonDocument &doc) {
  serializeJson(doc, Serial1);
  Serial1.write('\n');
}

void sendReply(const char *type, const String &id, const char *code) {
  JsonDocument doc;
  doc["v"] = 1;
  doc["type"] = type;
  doc["id"] = id;
  doc["code"] = code;
  doc["seq"] = ++seqNo;
  doc["uptime_ms"] = millis();
  sendDoc(doc);
}

void sendHello() {
  JsonDocument hello;
  hello["v"] = 1;
  hello["type"] = "hello";
  hello["seq"] = ++seqNo;
  hello["uptime_ms"] = millis();
  hello["firmware"] = "sauli-esp-s3-0.4";
  hello["boot_id"] = String(bootId, HEX);
  hello["sensor_mode"] = SWITCH_MODE ? "switch" : "hx711";
  sendDoc(hello);
}

void shiftAllOff() {
  digitalWrite(LATCH_PIN, LOW);
  shiftOut(DATA_PIN, CLOCK_PIN, MSBFIRST, 0); // IC2 (far register) first.
  shiftOut(DATA_PIN, CLOCK_PIN, MSBFIRST, 0); // IC1 second.
  digitalWrite(LATCH_PIN, HIGH);
  lastLightMask = 0;
}

LightMode parseMode(const char *name) {
  if (!name) return OFF;
  for (int i = 0; i < 4; ++i) if (strcmp(name, MODE_NAMES[i]) == 0) return LightMode(i);
  return OFF;
}

void updateLights() {
  uint32_t now = millis();
  uint16_t mask = renderLightMask(lightModes, pocketDoor, mediumDoor, now);
  // Sensor mask uses slot indices, not physical shift-register bit indices.
  // Disabled positions must never display deposit/retrieval guidance.
  if (!SWITCH_MODE) {
    for (uint8_t i = 0; i < 12; ++i) {
      if (!(HX711_ENABLED_MASK & (uint16_t(1) << i)))
        mask &= ~(uint16_t(1) << lightBit(i));
    }
  }
  if (mask == lastLightMask) return;
  digitalWrite(LATCH_PIN, LOW);
  shiftOut(DATA_PIN, CLOCK_PIN, MSBFIRST, uint8_t(mask >> 8));
  shiftOut(DATA_PIN, CLOCK_PIN, MSBFIRST, uint8_t(mask));
  digitalWrite(LATCH_PIN, HIGH);
  lastLightMask = mask;
#if SAULI_VERBOSE_DIAGNOSTICS
  // Limit animation logging so Serial Monitor cannot slow the sensor loop.
  if (now - lastMaskLogAt >= 1000) {
    Serial.printf("[LED] output mask: 0x%04X\n", mask);
    lastMaskLogAt = now;
  }
#endif
}

DoorState parseDoorState(const char *name) {
  if (name && strcmp(name, "open") == 0) return DOOR_OPEN;
  if (name && strcmp(name, "closed") == 0) return DOOR_CLOSED;
  return DOOR_UNKNOWN;
}

const char *doorStateName(DoorState state) {
  if (state == DOOR_OPEN) return "open";
  if (state == DOOR_CLOSED) return "closed";
  return "unknown";
}

void clearLightGroup(bool pocket) {
  int first = pocket ? 0 : 8, end = pocket ? 8 : 12;
  for (int slot = first; slot < end; ++slot) {
    lightModes[slot] = OFF;
    lightCommands[slot] = false;
  }
}

void applyDoorStates(DoorState nextPocket, DoorState nextMedium) {
  // Closing, unknown, and stale states discard that bank's cached command.
  // Reopening therefore needs a new guidance command and cannot resurrect one.
  if (nextPocket != DOOR_OPEN) clearLightGroup(true);
  if (nextMedium != DOOR_OPEN) clearLightGroup(false);
  pocketDoor = nextPocket;
  mediumDoor = nextMedium;
  updateLights();
}

void publishPresence(int i, const char *kind) {
  int freeIndex = -1;
  for (int n = 0; n < 48; ++n) if (!pendingEvents[n].active) { freeIndex = n; break; }
  if (freeIndex < 0) {
    Serial.println("SAULI presence queue full; event not sent");
    return;
  }
  PendingEvent &event = pendingEvents[freeIndex];
  event.active = true; event.slot = i; event.present = sensors[i].present;
  event.sequence = ++eventSeq; event.id = String(bootId, HEX) + "-" + String(eventSeq);
  event.kind = kind; event.lastSent = 0;
#if SAULI_VERBOSE_DIAGNOSTICS
  Serial.printf("[UART] queued %s %s present=%u seq=%lu\n", kind, CODES[i],
                event.present, static_cast<unsigned long>(event.sequence));
#endif
}

void sendPendingPresence() {
  uint32_t now = millis();
  PendingEvent *next = nullptr;
  for (PendingEvent &event : pendingEvents)
    if (event.active && (!next || event.sequence < next->sequence)) next = &event;
  if (!next || (next->lastSent && now - next->lastSent < 500)) return;
  PendingEvent &event = *next;
  JsonDocument doc;
  doc["v"] = 1; doc["type"] = "event"; doc["kind"] = event.kind;
  doc["event_id"] = event.id;
  doc["boot_id"] = String(bootId, HEX); doc["seq"] = event.sequence;
  doc["slot"] = CODES[event.slot]; doc["present"] = event.present;
  doc["source"] = SWITCH_MODE ? "switch" : "hx711";
  doc["uptime_ms"] = millis(); sendDoc(doc);
  event.lastSent = now;
}

void scanSwitches() {
  uint32_t now = millis();
  for (int i = 0; i < 12; ++i) {
    bool raw = digitalRead(DOUT_PINS[i]) == HIGH;
    if (raw != rawSwitch[i]) {
#if SAULI_VERBOSE_DIAGNOSTICS
      Serial.printf("[SENSOR] %s GPIO%u: %s -> %s\n", CODES[i], DOUT_PINS[i],
                    rawSwitch[i] ? "HIGH" : "LOW", raw ? "HIGH" : "LOW");
#endif
      rawSwitch[i] = raw; rawChangedAt[i] = now;
    }
    if (raw != stableSwitch[i] && now - rawChangedAt[i] >= DEBOUNCE_MS) {
      stableSwitch[i] = raw; sensors[i].present = raw;
#if SAULI_VERBOSE_DIAGNOSTICS
      Serial.printf("[SENSOR] %s debounced: %s\n", CODES[i], raw ? "PRESENT" : "EMPTY");
#endif
      publishPresence(i, raw ? "ITEM_PRESENT" : "ITEM_REMOVED");
    }
  }
}

void loadCalibration() {
  prefs.begin("sauli-hx711", false);
  for (int i = 0; i < 12; ++i) {
    String s = "s" + String(i);
    // Never reuse a previous boot's tare. It might include a stored item.
    // Capture a fresh, stable baseline at boot while all doors are closed.
    sensors[i].tare = 0;
    sensors[i].tareReady = false;
    sensors[i].countsPerGram = prefs.getFloat(s.c_str(), NAN);
    sensors[i].calibrated = isfinite(sensors[i].countsPerGram) && fabsf(sensors[i].countsPerGram) >= 1.0f;
  }
}

void sampleSharedClock() {
  uint16_t enabled = HX711_ENABLED_MASK & 0x0FFF;
  if (!enabled) return;
  // All enabled devices share PD_SCK. Do NOT clock an unready HX711:
  // the same 25 pulses reach every device and can desynchronise its frame.
  // When one is missing, we fail closed rather than produce false changes.
  for (int i = 0; i < 12; ++i) {
    if ((enabled & (uint16_t(1) << i)) && digitalRead(DOUT_PINS[i]) != LOW) return;
  }
  uint32_t values[12] = {};
  noInterrupts();
  for (int bit = 0; bit < 24; ++bit) {
    digitalWrite(HX_CLOCK_PIN, HIGH);
    delayMicroseconds(1);
    for (int i = 0; i < 12; ++i) {
      if (enabled & (uint16_t(1) << i))
        values[i] = (values[i] << 1) | uint32_t(digitalRead(DOUT_PINS[i]));
    }
    digitalWrite(HX_CLOCK_PIN, LOW);
    delayMicroseconds(1);
  }
  digitalWrite(HX_CLOCK_PIN, HIGH); // 25th pulse: channel A gain 128
  delayMicroseconds(1);
  digitalWrite(HX_CLOCK_PIN, LOW);
  interrupts();

  for (int i = 0; i < 12; ++i) {
    if (!(enabled & (uint16_t(1) << i))) continue;
    Sensor &s = sensors[i];
    s.raw = (values[i] & 0x800000UL) ? int32_t(values[i] | 0xFF000000UL) : int32_t(values[i]);
    s.hasRaw = s.ready = true;
    s.lastReady = millis();
    s.fault = "";
    if (!s.tareReady) {
      // Reject noisy startup windows rather than capturing a moving item.
      if (s.tareSamples && (int64_t(s.raw) - s.tareMin > BOOT_TARE_RAW_SPREAD_MAX ||
                            int64_t(s.tareMax) - s.raw > BOOT_TARE_RAW_SPREAD_MAX)) {
        s.tareSamples = 0; s.tareSum = 0;
        s.tareMin = INT32_MAX; s.tareMax = INT32_MIN;
      }
      s.tareSum += s.raw;
      ++s.tareSamples;
      if (s.raw < s.tareMin) s.tareMin = s.raw;
      if (s.raw > s.tareMax) s.tareMax = s.raw;
      if (s.tareSamples >= BOOT_TARE_SAMPLES) {
        s.tare = int32_t(s.tareSum / s.tareSamples);
        s.tareReady = true;
        s.filtered = 0.0f;
#if SAULI_VERBOSE_DIAGNOSTICS
        Serial.printf("[HX711] %s boot-tared to raw=%ld; calibrated=%u\n",
                      CODES[i], (long)s.tare, s.calibrated);
#endif
      }
      continue;
    }
    if (!s.calibrated) continue;
    float grams = float(int64_t(s.raw) - int64_t(s.tare)) / s.countsPerGram;
    if (!isfinite(grams)) { s.fault = "bad_calibration"; s.ready = false; continue; }
    s.filtered = isfinite(s.filtered) ? 0.7f * s.filtered + 0.3f * grams : grams;
    // No ITEM_PRESENT/ITEM_REMOVED events here: after reboot, zero can mean
    // occupied. The Pi compares calibrated changes with the authorized grant.
  }
}

void updateFaults() {
  for (int i = 0; i < 12; ++i) {
    Sensor &s = sensors[i];
    if (!(HX711_ENABLED_MASK & (uint16_t(1) << i))) {
      s.ready = false; s.fault = "disabled"; continue;
    }
    if (millis() - s.lastReady > SENSOR_TIMEOUT_MS) {
      s.ready = false;
      s.fault = "not_ready";
      s.filtered = NAN;
      s.pending = 0;
      // Preserve the last presence decision; an unplugged sensor is not a removal.
    }
  }
}

void telemetry() {
  JsonDocument doc;
  doc["v"] = 1; doc["type"] = "telemetry";
  doc["seq"] = ++seqNo; doc["uptime_ms"] = millis();
  doc["sensor_mode"] = SWITCH_MODE ? "switch" : "hx711";
  JsonObject doors = doc["doors"].to<JsonObject>();
  doors["pocket"] = doorStateName(pocketDoor);
  doors["medium"] = doorStateName(mediumDoor);
  doors["fresh"] = doorStateArmed;
  JsonArray slots = doc["slots"].to<JsonArray>();
  for (int i = 0; i < 12; ++i) {
    Sensor &s = sensors[i];
    JsonObject slot = slots.add<JsonObject>();
    slot["code"] = CODES[i]; slot["ready"] = s.ready;
    slot["dt_gpio"] = DOUT_PINS[i];
    if (s.hasRaw) slot["raw"] = s.raw; else slot["raw"] = nullptr;
    slot["tare_ready"] = SWITCH_MODE || s.tareReady;
    slot["calibrated"] = s.calibrated;
    if (s.ready && s.calibrated && isfinite(s.filtered)) slot["grams"] = s.filtered;
    else slot["grams"] = nullptr;
#if defined(SAULI_HX711_BENCH_CALIBRATION)
    // Live, signed boot-tared change for the development monitor without a
    // saved calibration factor. Kept separate from validated workflow grams.
    if (!SWITCH_MODE && s.ready && s.tareReady && s.hasRaw && !s.calibrated)
      slot["bench_estimated_grams"] =
        float(int64_t(s.raw) - int64_t(s.tare)) / BENCH_ESTIMATED_COUNTS_PER_GRAM;
#endif
    if (SWITCH_MODE && s.ready) slot["present"] = s.present;
    else slot["present"] = nullptr; // Pi owns HX711 logical occupancy
    slot["light_command"] = lightCommands[i];
    slot["light_mode"] = MODE_NAMES[lightModes[i]];
    slot["fault"] = s.fault;
  }
  sendDoc(doc);
}

int slotIndex(const char *code) {
  if (!code) return -1;
  for (int i = 0; i < 12; ++i) if (strcmp(code, CODES[i]) == 0) return i;
  return -1;
}

bool duplicate(const String &id) {
  for (const String &previous : recentIds) if (previous.length() && previous == id) return true;
  recentIds[recentIndex++ % 8] = id;
  return false;
}

void handleLine(const char *line) {
  JsonDocument doc;
  if (deserializeJson(doc, line) || doc["v"].as<int>() != 1 || !doc["type"].is<const char *>()) {
#if SAULI_VERBOSE_DIAGNOSTICS
    Serial.println("[UART] Invalid frame received");
#endif
    return;
  }
  const char *type = doc["type"];
  if (strcmp(type, "ping") == 0) {
    JsonDocument pong; pong["v"] = 1; pong["type"] = "pong";
    pong["seq"] = doc["seq"] | 0; pong["uptime_ms"] = millis(); sendDoc(pong);
    return;
  }
  if (strcmp(type, "identify") == 0) { sendHello(); return; }
  if (strcmp(type, "status") == 0) { telemetry(); return; }
  if (strcmp(type, "event_ack") == 0) {
    const char *eventId = doc["event_id"] | "";
    for (PendingEvent &event : pendingEvents) if (event.active && event.id == eventId) {
#if SAULI_VERBOSE_DIAGNOSTICS
      Serial.printf("[UART] acknowledged %s %s\n", event.kind.c_str(), CODES[event.slot]);
#endif
      event.active = false; event.id = ""; event.kind = ""; break;
    }
    return;
  }
  if (strcmp(type, "snapshot") == 0) {
    // Boot-tared HX711 readings cannot describe absolute occupancy. Never
    // publish an all-empty snapshot when a stored item may still be inside.
    if (SWITCH_MODE) {
      for (int i = 0; i < 12; ++i) publishPresence(i, "SENSOR_SNAPSHOT");
    } else telemetry();
    return;
  }
  if (strcmp(type, "command") != 0) {
#if SAULI_VERBOSE_DIAGNOSTICS
    Serial.printf("[UART] Unsupported frame type: %s\n", type);
#endif
    return;
  }
  String id = doc["id"] | "";
  if (!id.length() || id.length() > 80) return;
  if (duplicate(id)) { sendReply("ack", id, "duplicate_ignored"); return; }
  const char *action = doc["action"] | "";
#if SAULI_VERBOSE_DIAGNOSTICS
  Serial.printf("[LED] received command: %s\n", action);
#endif
  if (strcmp(action, "set_door_states") == 0) {
    JsonObjectConst doors = doc["doors"].as<JsonObjectConst>();
    const char *pocket = doors["pocket"] | "";
    const char *medium = doors["medium"] | "";
    if (doors.isNull() ||
        (strcmp(pocket, "open") != 0 && strcmp(pocket, "closed") != 0 && strcmp(pocket, "unknown") != 0) ||
        (strcmp(medium, "open") != 0 && strcmp(medium, "closed") != 0 && strcmp(medium, "unknown") != 0)) {
      sendReply("error", id, "invalid_door_states"); return;
    }
    applyDoorStates(parseDoorState(pocket), parseDoorState(medium));
    lastDoorStateAt = millis(); doorStateArmed = true;
    sendReply("ack", id, "door_states_updated"); return;
  }
  int i = slotIndex(doc["slot"] | "");
  if (strcmp(action, "set_all_lights") == 0) {
    JsonObjectConst modes = doc["modes"].as<JsonObjectConst>();
    if (modes.isNull()) { sendReply("error", id, "invalid_modes"); return; }
    for (int slot = 0; slot < 12; ++slot) {
      const char *name = modes[CODES[slot]] | "OFF";
      bool valid = false;
      for (const char *mode : MODE_NAMES) if (strcmp(name, mode) == 0) valid = true;
      if (!valid) { sendReply("error", id, "invalid_modes"); return; }
    }
    for (int slot = 0; slot < 12; ++slot) {
      LightMode next = parseMode(modes[CODES[slot]] | "OFF");
      if (!doorAllowsSlot(slot, pocketDoor, mediumDoor)) next = OFF;
#if SAULI_VERBOSE_DIAGNOSTICS
      if (lightModes[slot] != next)
        Serial.printf("[LED] %s: %s -> %s\n", CODES[slot], MODE_NAMES[lightModes[slot]], MODE_NAMES[next]);
#endif
      lightModes[slot] = next;
      lightCommands[slot] = next != OFF;
    }
    lastGuidanceAt = millis(); guidanceArmed = true;
    updateLights(); sendReply("ack", id, "lights_updated"); return;
  }
  if (i < 0) { sendReply("error", id, "unknown_slot"); return; }
  Sensor &s = sensors[i];
  if (strcmp(action, "tare") == 0) {
    if (SWITCH_MODE) { sendReply("error", id, "switch_mode"); return; }
    if (!s.ready || !s.hasRaw) { sendReply("error", id, "sensor_not_ready"); return; }
    s.tare = s.raw; s.filtered = 0.0f; s.tareReady = true;
    // Session baseline is never changed by this command; only use when idle.
    // Deliberately not persisted: startup tare always happens after reboot.
    sendReply("ack", id, "tared"); return;
  }
  if (strcmp(action, "calibrate") == 0) {
    if (SWITCH_MODE) { sendReply("error", id, "switch_mode"); return; }
    float reference = doc["reference_grams"] | 0.0f;
    if (!s.ready || !s.hasRaw || !s.tareReady || reference <= 0 || reference > 10000) {
      sendReply("error", id, "invalid_calibration"); return;
    }
    float scale = float(int64_t(s.raw) - int64_t(s.tare)) / reference;
    if (!isfinite(scale) || fabsf(scale) < 1.0f) {
      sendReply("error", id, "invalid_calibration"); return;
    }
    s.countsPerGram = scale; s.calibrated = true; s.filtered = NAN;
    String key = "s" + String(i); prefs.putFloat(key.c_str(), scale);
    sendReply("ack", id, "calibrated"); return;
  }
  if (strcmp(action, "set_light") == 0) {
    const char *name = doc["mode"] | "";
    for (int mode = 0; mode < 4; ++mode) if (strcmp(name, MODE_NAMES[mode]) == 0) {
      LightMode next = doorAllowsSlot(i, pocketDoor, mediumDoor) ? LightMode(mode) : OFF;
#if SAULI_VERBOSE_DIAGNOSTICS
      if (lightModes[i] != next)
        Serial.printf("[LED] %s: %s -> %s\n", CODES[i], MODE_NAMES[lightModes[i]], MODE_NAMES[next]);
#endif
      lightModes[i] = next; lightCommands[i] = next != OFF; updateLights();
      sendReply("ack", id, "light_updated"); return;
    }
    sendReply("error", id, "invalid_mode"); return;
  }
#if SAULI_VERBOSE_DIAGNOSTICS
  Serial.printf("[UART] Unsupported command: %s\n", action);
#endif
  sendReply("error", id, "unsupported_action");
}

void pollSerial() {
  while (Serial1.available()) {
    int c = Serial1.read();
    if (c == '\n') {
      if (!discardLine && lineLength) { lineBuffer[lineLength] = 0; handleLine(lineBuffer); }
      lineLength = 0; discardLine = false;
    } else if (!discardLine && c != '\r') {
      if (lineLength >= MAX_LINE) {
#if SAULI_VERBOSE_DIAGNOSTICS
        Serial.println("[UART] Oversized frame discarded");
#endif
        discardLine = true; lineLength = 0;
      }
      else lineBuffer[lineLength++] = char(c);
    }
  }
}

// Use USB CDC, not the Pi UART, for bench calibration. Only compiled in
// HX711 mode. Run TARE with the platform steady, then add a known test mass
// and run CALIBRATE with that mass in grams. Do not calibrate during a workflow.
void pollUsbCalibration() {
#if defined(SAULI_HX711_BENCH_CALIBRATION)
  if (SWITCH_MODE) return;
  while (Serial.available()) {
    char c = char(Serial.read());
    if (c == '\r') continue;
    if (c == '\n') {
      usbBuffer[usbLength] = 0;
      char code[12] = {};
      float grams = 0.0f;
      int i = -1;
      if (sscanf(usbBuffer, "TARE %11s", code) == 1 &&
          strncmp(usbBuffer, "TARE ", 5) == 0) {
        i = slotIndex(code);
        if (i < 0 || !sensors[i].ready || !sensors[i].hasRaw) {
          Serial.println("[HX711] TARE rejected: slot/sensor unavailable");
        } else {
          sensors[i].tare = sensors[i].raw;
          sensors[i].tareReady = true;
          sensors[i].filtered = 0.0f;
          Serial.printf("[HX711] %s tared at raw=%ld (RAM only)\n", code,
                        (long)sensors[i].tare);
        }
      } else if (sscanf(usbBuffer, "CALIBRATE %11s %f", code, &grams) == 2 &&
                 strncmp(usbBuffer, "CALIBRATE ", 10) == 0) {
        i = slotIndex(code);
        if (i < 0 || !sensors[i].ready || !sensors[i].tareReady ||
            grams <= 0.0f || grams > 10000.0f) {
          Serial.println("[HX711] CALIBRATE rejected: bad slot/weight");
        } else {
          float scale = float(int64_t(sensors[i].raw) - sensors[i].tare) / grams;
          if (!isfinite(scale) || fabsf(scale) < 1.0f) {
            Serial.println("[HX711] CALIBRATE rejected: insufficient signal");
          } else {
            sensors[i].countsPerGram = scale;
            sensors[i].calibrated = true;
            sensors[i].filtered = NAN;
            String key = "s" + String(i);
            prefs.putFloat(key.c_str(), scale);
            Serial.printf("[HX711] %s scale=%.3f counts/g saved\n", code, scale);
          }
        }
      } else if (strcmp(usbBuffer, "STATUS") == 0) {
        for (int n = 0; n < 12; ++n)
          Serial.printf("[HX711] %s GPIO%u raw=%ld tare=%ld ready=%u calibrated=%u grams=%.2f\n",
                        CODES[n], DOUT_PINS[n], (long)sensors[n].raw,
                        (long)sensors[n].tare, sensors[n].tareReady,
                        sensors[n].calibrated, sensors[n].filtered);
      } else if (usbLength) Serial.println("[HX711] Unknown command");
      usbLength = 0;
    } else if (usbLength < sizeof(usbBuffer) - 1) usbBuffer[usbLength++] = c;
    else usbLength = 0;
  }
#else
  // No USB calibration surface in the deployment build.
#endif
}

void setup() {
  pinMode(DATA_PIN, OUTPUT); pinMode(CLOCK_PIN, OUTPUT); pinMode(LATCH_PIN, OUTPUT);
  if (!SWITCH_MODE) { pinMode(HX_CLOCK_PIN, OUTPUT); digitalWrite(HX_CLOCK_PIN, LOW); }
  shiftAllOff();
  for (int i = 0; i < 12; ++i) {
    pinMode(DOUT_PINS[i], SWITCH_MODE ? INPUT_PULLDOWN : INPUT);
    if (SWITCH_MODE) {
      rawSwitch[i] = stableSwitch[i] = digitalRead(DOUT_PINS[i]) == HIGH;
      sensors[i].ready = true; sensors[i].present = stableSwitch[i]; sensors[i].fault = "";
    }
  }
  if (!SWITCH_MODE) loadCalibration();
  bootId = esp_random();
  Serial.begin(115200);  // Native USB CDC debug, separate from the Pi protocol.
  Serial1.begin(BAUD, SERIAL_8N1, UART_RX, UART_TX);
#if SAULI_VERBOSE_DIAGNOSTICS
  Serial.printf("[BOOT] SAULI ESP32-S3 initialized; sensor mode=%s, UART=%lu baud\n",
                SWITCH_MODE ? "switch" : "hx711", static_cast<unsigned long>(BAUD));
#endif
  sendHello();
  if (SWITCH_MODE) for (int i = 0; i < 12; ++i) publishPresence(i, "SENSOR_SNAPSHOT");
}

void loop() {
  pollSerial();
  pollUsbCalibration();
  if (guidanceArmed && millis() - lastGuidanceAt > GUIDANCE_TIMEOUT_MS) {
    for (int slot = 0; slot < 12; ++slot) {
      lightModes[slot] = OFF; lightCommands[slot] = false;
    }
    guidanceArmed = false;
    Serial.println("[LED] Guidance expired; all outputs off");
  }
  if (doorStateArmed && millis() - lastDoorStateAt > DOOR_STATE_TIMEOUT_MS) {
    applyDoorStates(DOOR_UNKNOWN, DOOR_UNKNOWN);
    doorStateArmed = false;
    Serial.println("[LED] Door states stale; all compartment outputs off");
  }
  if (SWITCH_MODE) scanSwitches();
  else { sampleSharedClock(); updateFaults(); }
  sendPendingPresence();
  updateLights();
  if (millis() - lastTelemetry >= TELEMETRY_MS) { lastTelemetry = millis(); telemetry(); }
  delay(2);
}
