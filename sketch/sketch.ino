// INTERCOM: MCU side (STM32U585 on the UNO Q)
//
// Owns the Qwiic bus, the thermal printer's UART and the on-board LED matrix:
//   * discovers any number of Modulino Buttons (3 memo slots each), up to 2
//     Modulino Knobs and up to 2 Modulino Pixels, and gives each newly plugged
//     module its own I2C address (plug-in order = slot order)
//   * reports button / knob events to Linux over the Bridge
//   * blinks the slot LEDs in the pattern Linux asks for (recording, alarm...)
//   * streams receipts to a CSN-A2 on Serial3 (SCL = D21 TX, SDA = D20 RX)
//
// Linux (python/main.py) owns every memo; this sketch only reports input and
// renders what it's told. The bus code comes from Humdrum, the printer queue
// from BirdBox.

#include <Arduino_RouterBridge.h>
#include <Arduino_LED_Matrix.h>
#include <Wire.h>
#include <vector>
#include <stm32u5xx.h>

// ---------------------------------------------------------------------------
// Bus layout
// ---------------------------------------------------------------------------
// Modulinos answer every read with a "pinstrap" byte first, which identifies
// the module type whatever address it has been moved to.
static const uint8_t PINSTRAP_BUTTONS = 0x7C;
static const uint8_t PINSTRAP_KNOB_A = 0x74;
static const uint8_t PINSTRAP_KNOB_B = 0x76;
static const uint8_t PINSTRAP_PIXELS = 0x6C;

static const uint8_t BUTTONS_DEFAULT_ADDR = 0x3E;  // factory address
static const uint8_t BUTTONS_FIRST_ADDR = 0x40;
static const uint8_t BUTTONS_LAST_ADDR = 0x5F;
static const uint8_t RESERVED_ADDRS[] = { 0x44 };  // Modulino Thermo is fixed here

static const uint8_t KNOB_DEFAULT_ADDRS[] = { 0x3A, 0x3B };
static const uint8_t KNOB_FIRST_ADDR = 0x60;
static const uint8_t KNOB_LAST_ADDR = 0x67;
static const int MAX_KNOBS = 2;

static const uint8_t PIXELS_DEFAULT_ADDR = 0x36;
static const uint8_t PIXELS_FIRST_ADDR = 0x70;
static const uint8_t PIXELS_LAST_ADDR = 0x77;
static const int MAX_PIXELS = 2;
static const int PIXELS_LEDS = 8;

static const int MAX_MODULES = 6;  // the INTERCOM front panel has 6 module positions
static const int PADS_PER_MODULE = 3;
static const int MAX_PADS = MAX_MODULES * PADS_PER_MODULE;

// ---------------------------------------------------------------------------
// Timing
// ---------------------------------------------------------------------------
static const uint32_t BUS_HZ = 100000;  // a chain of Qwiic cables is too much load for 400 kHz
static const uint32_t SCAN_INTERVAL_MS = 1000;
static const uint32_t POLL_INTERVAL_MS = 10;
static const uint32_t KNOB_REPORT_MS = 15;
static const uint32_t KNOB_LONG_MS = 700;
static const uint32_t DEBOUNCE_MS = 12;
static const uint8_t KNOB_STABLE_READS = 3;
static const int16_t KNOB_MAX_STEP = 40;

// Slot LED patterns, as sent by Linux in set_states()
enum SlotState : uint8_t {
  SLOT_EMPTY = 0,
  SLOT_LOADED = 1,
  SLOT_RECORDING = 2,   // fast blink
  SLOT_PROCESSING = 3,  // slow blink: transcribing / tidying
  SLOT_PLAYING = 4,     // flicker
  SLOT_ALARM = 5,       // double blink: a reminder is due
  SLOT_PRINTING = 6,    // medium blink
  SLOT_NEXT = 7,        // empty, but the next memo goes here: a short blip every 2 s
  SLOT_ARMED = 8,       // held: lights while the press would print / delete
};

struct ButtonsModule {
  uint8_t addr;
  bool down[PADS_PER_MODULE];
  uint32_t changedAt[PADS_PER_MODULE];
  uint32_t downAt[PADS_PER_MODULE];
  bool holdSent[PADS_PER_MODULE];
  uint8_t ledMask;  // last mask written, 0xFF = unknown
};

struct KnobModule {
  uint8_t addr;
  int16_t last;
  int32_t accum;
  uint32_t lastReport;
  bool down;
  bool rawLast;
  uint8_t rawRun;
  uint32_t downAt;
  bool longSent;
  int16_t jumpPos;
  uint8_t jumpRun;
};

struct PixelsModule {
  uint8_t addr;
  uint8_t rgb[PIXELS_LEDS * 3];  // what Linux wants shown
  uint8_t shown[PIXELS_LEDS * 3];
  bool dirty;
};

Arduino_LED_Matrix matrix;
ButtonsModule modules[MAX_MODULES];
int moduleCount = 0;
KnobModule knobs[MAX_KNOBS];
int knobCount = 0;
PixelsModule pixels[MAX_PIXELS];
int pixelsCount = 0;
uint8_t pixelsBrightness = 4;  // of 31: the chain shares one 3.3 V supply
String busReport;
bool busReported = false;
uint32_t badReads = 0;

uint8_t padStates[MAX_PADS];
uint32_t holdMs = 700;
uint32_t lastScan = 0;
uint32_t lastPoll = 0;
bool topologyDirty = true;
bool enrolHold = false;

struct k_mutex frameMutex;
uint8_t pendingFrame[104];
bool framePending = false;

// ---------------------------------------------------------------------------
// Raw Modulino I/O
// ---------------------------------------------------------------------------

// Free the bus when a module is holding SDA low (the MCU restarted mid-read).
// Qwiic on the UNO Q: PD12 SCL, PD13 SDA, I2C4.
bool recoverBus() {
  static const uint32_t SCL_PIN = 12, SDA_PIN = 13;
  GPIO_TypeDef* g = GPIOD;
  RCC->AHB2ENR1 |= RCC_AHB2ENR1_GPIODEN;
  if (g->IDR & (1u << SDA_PIN)) return false;
  uint32_t moder = g->MODER, otyper = g->OTYPER;
  g->BSRR = (1u << SCL_PIN) | (1u << SDA_PIN);
  g->OTYPER |= (1u << SCL_PIN) | (1u << SDA_PIN);
  g->MODER = (g->MODER & ~((3u << SCL_PIN * 2) | (3u << SDA_PIN * 2))) | (1u << SCL_PIN * 2) | (1u << SDA_PIN * 2);
  for (int i = 0; i < 18 && !(g->IDR & (1u << SDA_PIN)); i++) {
    g->BRR = 1u << SCL_PIN;
    delayMicroseconds(5);
    g->BSRR = 1u << SCL_PIN;
    delayMicroseconds(5);
  }
  g->BRR = 1u << SDA_PIN;
  delayMicroseconds(5);
  g->BSRR = 1u << SDA_PIN;
  delayMicroseconds(5);
  g->OTYPER = otyper;
  g->MODER = moder;
  if (I2C4->CR1 & I2C_CR1_PE) {
    I2C4->CR1 &= ~I2C_CR1_PE;
    delayMicroseconds(5);
    I2C4->CR1 |= I2C_CR1_PE;
  }
  return true;
}

bool probe(uint8_t addr) {
  Wire1.beginTransmission(addr);
  return Wire1.endTransmission() == 0;
}

bool modRead(uint8_t addr, uint8_t* buf, int n, uint8_t* pinstrap = nullptr) {
  int got = Wire1.requestFrom(addr, (uint8_t)(n + 1));
  if (got < n + 1) {
    while (Wire1.available()) Wire1.read();
    return false;
  }
  uint8_t p = Wire1.read();
  if (pinstrap) *pinstrap = p;
  for (int i = 0; i < n; i++) buf[i] = Wire1.read();
  while (Wire1.available()) Wire1.read();
  return true;
}

void modWrite(uint8_t addr, const uint8_t* buf, int n) {
  Wire1.beginTransmission(addr);
  Wire1.write(buf, n);
  Wire1.endTransmission();
}

void flashModule(uint8_t addr) {
  const uint8_t on[3] = { 1, 1, 1 }, off[3] = { 0, 0, 0 };
  for (int i = 0; i < 3; i++) {
    modWrite(addr, on, 3);
    delay(80);
    modWrite(addr, off, 3);
    delay(80);
  }
}

// Arduino's Modulino AddressChanger protocol. The module stores the address in
// flash and uses it after a power cycle: the user replugs that one module.
void sendAddress(uint8_t from, uint8_t to) {
  uint8_t data[40] = { 'C', 'F', (uint8_t)(to * 2) };
  Wire1.beginTransmission(from);
  Wire1.write(data, sizeof(data));
  Wire1.endTransmission();
  delay(50);
}

uint8_t pendingTo = 0, pendingPin = 0;
uint32_t pendingSince = 0;
static const uint32_t ENROL_RESEND_MS = 20000;
enum EnrolState { ENROL_REPLUG = 1, ENROL_DONE = 2, ENROL_RESET = 3 };

void enrol(uint8_t from, uint8_t pin, uint8_t target) {
  if (!target) return;
  uint32_t now = millis();
  if (pendingTo && now - pendingSince < ENROL_RESEND_MS) return;
  sendAddress(from, target);
  pendingTo = target;
  pendingPin = pin;
  pendingSince = now;
  Bridge.notify("enrol", (int)target, (int)ENROL_REPLUG);
}

void checkEnrolled(uint8_t addr, uint8_t pin) {
  if (!pendingTo || addr != pendingTo || pin != pendingPin) return;
  pendingTo = 0;
  Bridge.notify("enrol", (int)addr, (int)ENROL_DONE);
  if (pin == PINSTRAP_BUTTONS) flashModule(addr);
}

bool isReserved(uint8_t a) {
  for (uint8_t r : RESERVED_ADDRS)
    if (r == a) return true;
  return false;
}

// ---------------------------------------------------------------------------
// Discovery
// ---------------------------------------------------------------------------

int findModule(uint8_t addr) {
  for (int i = 0; i < moduleCount; i++)
    if (modules[i].addr == addr) return i;
  return -1;
}

void addModule(uint8_t addr) {
  if (moduleCount >= MAX_MODULES) return;
  ButtonsModule& m = modules[moduleCount++];
  memset(&m, 0, sizeof(m));
  m.addr = addr;
  m.ledMask = 0xFF;
  for (int i = moduleCount - 1; i > 0 && modules[i].addr < modules[i - 1].addr; i--) {
    ButtonsModule t = modules[i];
    modules[i] = modules[i - 1];
    modules[i - 1] = t;
  }
  topologyDirty = true;
}

uint8_t nextFreeButtonsAddr() {
  for (uint8_t a = BUTTONS_FIRST_ADDR; a <= BUTTONS_LAST_ADDR; a++) {
    if (isReserved(a)) continue;
    if (findModule(a) >= 0 || probe(a)) continue;
    return a;
  }
  return 0;
}

int findKnob(uint8_t addr) {
  for (int i = 0; i < knobCount; i++)
    if (knobs[i].addr == addr) return i;
  return -1;
}

void addKnob(uint8_t addr) {
  if (knobCount >= MAX_KNOBS) return;
  KnobModule& k = knobs[knobCount++];
  memset(&k, 0, sizeof(k));
  k.addr = addr;
  uint8_t b[3];
  if (modRead(addr, b, 3)) k.last = (int16_t)(b[0] | (b[1] << 8));
  topologyDirty = true;
}

bool isKnobDefault(uint8_t a) {
  for (uint8_t d : KNOB_DEFAULT_ADDRS)
    if (d == a) return true;
  return false;
}

uint8_t nextFreeKnobAddr() {
  for (uint8_t a = KNOB_FIRST_ADDR; a <= KNOB_LAST_ADDR; a++)
    if (findKnob(a) < 0 && !probe(a)) return a;
  return 0;
}

int findPixels(uint8_t addr) {
  for (int i = 0; i < pixelsCount; i++)
    if (pixels[i].addr == addr) return i;
  return -1;
}

void addPixels(uint8_t addr) {
  if (pixelsCount >= MAX_PIXELS) return;
  PixelsModule& px = pixels[pixelsCount++];
  memset(&px, 0, sizeof(px));
  px.addr = addr;
  px.dirty = true;
  topologyDirty = true;
}

uint8_t nextFreePixelsAddr() {
  for (uint8_t a = PIXELS_FIRST_ADDR; a <= PIXELS_LAST_ADDR; a++)
    if (findPixels(a) < 0 && !probe(a)) return a;
  return 0;
}

void scanBus() {
  bool seen[MAX_MODULES] = { false };
  bool knobSeen[MAX_KNOBS] = { false };
  bool pixelsSeen[MAX_PIXELS] = { false };
  String report;
  bool defaultSeen = false;

  for (uint8_t addr = 0x08; addr <= 0x77; addr++) {
    if (!probe(addr)) continue;
    uint8_t pin = 0, scratch[3];
    bool ok = modRead(addr, scratch, 1, &pin);
    if (report.length()) report += ",";
    report += String(addr, HEX) + ":" + (ok ? String(pin, HEX) : String("?"));
    if (!ok) continue;

    if (pin == PINSTRAP_BUTTONS) {
      if (addr == BUTTONS_DEFAULT_ADDR) {
        defaultSeen = true;
        if (!enrolHold) enrol(addr, pin, nextFreeButtonsAddr());
        continue;
      }
      if (addr < BUTTONS_FIRST_ADDR || addr > BUTTONS_LAST_ADDR) continue;
      checkEnrolled(addr, pin);
      int idx = findModule(addr);
      if (idx < 0) {
        addModule(addr);
        idx = findModule(addr);
      }
      if (idx >= 0) seen[idx] = true;
    } else if (pin == PINSTRAP_PIXELS) {
      if (addr == PIXELS_DEFAULT_ADDR) {
        defaultSeen = true;
        if (!enrolHold) enrol(addr, pin, nextFreePixelsAddr());
        continue;
      }
      if (addr < PIXELS_FIRST_ADDR || addr > PIXELS_LAST_ADDR) continue;
      checkEnrolled(addr, pin);
      int idx = findPixels(addr);
      if (idx < 0) {
        addPixels(addr);
        idx = findPixels(addr);
      }
      if (idx >= 0) pixelsSeen[idx] = true;
    } else if (pin == PINSTRAP_KNOB_A || pin == PINSTRAP_KNOB_B) {
      if (isKnobDefault(addr)) {
        defaultSeen = true;
        if (!enrolHold) enrol(addr, pin, nextFreeKnobAddr());
        continue;
      }
      if (addr < KNOB_FIRST_ADDR || addr > KNOB_LAST_ADDR) continue;
      checkEnrolled(addr, pin);
      int idx = findKnob(addr);
      if (idx < 0) {
        addKnob(addr);
        idx = findKnob(addr);
      }
      if (idx >= 0) knobSeen[idx] = true;
    }
  }

  for (int i = moduleCount - 1; i >= 0; i--) {
    if (seen[i]) continue;
    for (int j = i; j < moduleCount - 1; j++) modules[j] = modules[j + 1];
    moduleCount--;
    topologyDirty = true;
  }
  for (int i = knobCount - 1; i >= 0; i--) {
    if (knobSeen[i]) continue;
    for (int j = i; j < knobCount - 1; j++) knobs[j] = knobs[j + 1];
    knobCount--;
    topologyDirty = true;
  }
  for (int i = pixelsCount - 1; i >= 0; i--) {
    if (pixelsSeen[i]) continue;
    for (int j = i; j < pixelsCount - 1; j++) pixels[j] = pixels[j + 1];
    pixelsCount--;
    topologyDirty = true;
  }
  if (!defaultSeen) enrolHold = false;
  if (!report.length()) report = recoverBus() ? "stuck" : "empty";
  if (report != busReport || !busReported) {
    busReport = report;
    busReported = true;
    Bridge.notify("bus", busReport);
  }
}

void reportTopology() {
  String addrs, knobAddrs, pixelsAddrs;
  for (int i = 0; i < moduleCount; i++) {
    if (i) addrs += ",";
    addrs += String(modules[i].addr, HEX);
    modules[i].ledMask = 0xFF;
  }
  for (int i = 0; i < knobCount; i++) {
    if (i) knobAddrs += ",";
    knobAddrs += String(knobs[i].addr, HEX);
  }
  for (int i = 0; i < pixelsCount; i++) {
    if (i) pixelsAddrs += ",";
    pixelsAddrs += String(pixels[i].addr, HEX);
    pixels[i].dirty = true;
  }
  Bridge.notify("topology", moduleCount, addrs, knobAddrs, pixelsAddrs);
}

// The same, asked for by Linux every few seconds: "count;buttons;knobs;pixels;bus".
// A safety net in case a topology notification is missed (e.g. sent before the
// Python side had registered its handler).
String getTopology() {
  String out = String(moduleCount) + ";";
  for (int i = 0; i < moduleCount; i++) { if (i) out += ","; out += String(modules[i].addr, HEX); }
  out += ";";
  for (int i = 0; i < knobCount; i++) { if (i) out += ","; out += String(knobs[i].addr, HEX); }
  out += ";";
  for (int i = 0; i < pixelsCount; i++) { if (i) out += ","; out += String(pixels[i].addr, HEX); }
  out += ";" + busReport;
  return out;
}

// ---------------------------------------------------------------------------
// Input
// ---------------------------------------------------------------------------

void pollButtons(uint32_t now) {
  for (int mi = 0; mi < moduleCount; mi++) {
    ButtonsModule& m = modules[mi];
    uint8_t b[3], pin = 0;
    if (!modRead(m.addr, b, 3, &pin)) continue;
    // a glitched transfer (all 0xFF) would otherwise look like a press
    if (pin != PINSTRAP_BUTTONS || b[0] > 1 || b[1] > 1 || b[2] > 1) {
      badReads++;
      continue;
    }
    for (int k = 0; k < PADS_PER_MODULE; k++) {
      int pad = mi * PADS_PER_MODULE + k;
      bool pressed = b[k] != 0;
      if (pressed != m.down[k] && now - m.changedAt[k] >= DEBOUNCE_MS) {
        m.down[k] = pressed;
        m.changedAt[k] = now;
        if (pressed) {
          m.downAt[k] = now;
          m.holdSent[k] = false;
          Bridge.notify("pad_down", pad);
        } else {
          Bridge.notify("pad_up", pad, (int)(now - m.downAt[k]));
        }
      }
      if (m.down[k] && !m.holdSent[k] && now - m.downAt[k] >= holdMs) {
        m.holdSent[k] = true;
        Bridge.notify("pad_hold", pad);
      }
    }
  }
}

void pollKnob(int ki, uint32_t now) {
  KnobModule& k = knobs[ki];
  uint8_t b[3], pin = 0;
  if (!modRead(k.addr, b, 3, &pin)) return;
  if ((pin != PINSTRAP_KNOB_A && pin != PINSTRAP_KNOB_B) || b[2] > 1) {
    badReads++;
    return;
  }
  int16_t pos = (int16_t)(b[0] | (b[1] << 8));
  int16_t step = (int16_t)(pos - k.last);
  if (abs(step) > KNOB_MAX_STEP) {
    // a knob that restarted counts from 0 again: follow it once readings agree
    if (k.jumpRun && abs((int16_t)(pos - k.jumpPos)) <= KNOB_MAX_STEP) {
      if (++k.jumpRun >= KNOB_STABLE_READS) {
        k.last = pos;
        k.jumpRun = 0;
      }
    } else {
      k.jumpRun = 1;
    }
    k.jumpPos = pos;
    return;
  }
  k.jumpRun = 0;
  k.accum += step;
  k.last = pos;

  bool raw = b[2] != 0;
  if (raw == k.rawLast) {
    if (k.rawRun < 255) k.rawRun++;
  } else {
    k.rawLast = raw;
    k.rawRun = 1;
  }
  bool pressed = k.rawRun >= KNOB_STABLE_READS ? raw : k.down;
  if (k.accum != 0 && now - k.lastReport >= KNOB_REPORT_MS) {
    Bridge.notify("knob_turn", ki, (int)k.accum);
    k.accum = 0;
    k.lastReport = now;
  }
  if (pressed && !k.down) {
    k.down = true;
    k.downAt = now;
    k.longSent = false;
    Bridge.notify("knob_down", ki);  // so Linux can show the hold filling up on the Pixels
  } else if (!pressed && k.down) {
    k.down = false;
    if (!k.longSent) Bridge.notify("knob_click", ki);
    Bridge.notify("knob_up", ki);
  }
  if (k.down && !k.longSent && now - k.downAt >= KNOB_LONG_MS) {
    k.longSent = true;
    Bridge.notify("knob_long", ki);
  }
}

// ---------------------------------------------------------------------------
// Output
// ---------------------------------------------------------------------------

bool ledFor(uint8_t state, uint32_t now) {
  switch (state) {
    case SLOT_LOADED: return true;
    case SLOT_RECORDING: return (now / 120) % 2;
    case SLOT_PROCESSING: return (now / 450) % 2;
    case SLOT_PLAYING: return (now / 60) % 2;
    case SLOT_ALARM: {  // blink-blink, pause
      uint32_t t = now % 1000;
      return t < 100 || (t >= 200 && t < 300);
    }
    case SLOT_PRINTING: return (now / 250) % 2;
    case SLOT_NEXT: return now % 2000 < 60;
    case SLOT_ARMED: return true;
    default: return false;
  }
}

void refreshLeds(uint32_t now) {
  for (int mi = 0; mi < moduleCount; mi++) {
    ButtonsModule& m = modules[mi];
    uint8_t mask = 0;
    for (int k = 0; k < PADS_PER_MODULE; k++)
      if (ledFor(padStates[mi * PADS_PER_MODULE + k], now)) mask |= 1 << k;
    if (mask == m.ledMask) continue;
    uint8_t buf[3] = { (uint8_t)(mask & 1), (uint8_t)((mask >> 1) & 1), (uint8_t)((mask >> 2) & 1) };
    modWrite(m.addr, buf, 3);
    m.ledMask = mask;
  }
}

// Modulino Pixels frame: 4 bytes per LED (0xE0 | brightness, blue, green, red).
void refreshPixels() {
  for (int i = 0; i < pixelsCount; i++) {
    PixelsModule& px = pixels[i];
    if (!px.dirty && memcmp(px.rgb, px.shown, sizeof(px.rgb)) == 0) continue;
    uint8_t buf[PIXELS_LEDS * 4];
    for (int l = 0; l < PIXELS_LEDS; l++) {
      buf[l * 4] = 0xE0 | pixelsBrightness;
      buf[l * 4 + 1] = px.rgb[l * 3 + 2];
      buf[l * 4 + 2] = px.rgb[l * 3 + 1];
      buf[l * 4 + 3] = px.rgb[l * 3];
    }
    modWrite(px.addr, buf, sizeof(buf));
    memcpy(px.shown, px.rgb, sizeof(px.rgb));
    px.dirty = false;
  }
}

// ---------------------------------------------------------------------------
// Thermal printer (from BirdBox): base64 chunks into a ring buffer, drained
// to the UART from loop() so printing never stalls the buttons.
// ---------------------------------------------------------------------------

arduino::ZephyrSerial* printerPort = &Serial3;
#define PRINTER (*printerPort)
bool printerStarted = false;
long printRate = 0;  // bytes per second, 0 = as fast as the baud rate allows
float printAllowance = 0;
unsigned long printPacedAt = 0;
const float PRINT_BURST = 256;
const int PRINT_BUFFER_SIZE = 4096;
uint8_t printBuffer[PRINT_BUFFER_SIZE];
int printHead = 0;
int printCount = 0;

int printFree() {
  return PRINT_BUFFER_SIZE - printCount;
}

int b64value(char c) {
  if (c >= 'A' && c <= 'Z') return c - 'A';
  if (c >= 'a' && c <= 'z') return c - 'a' + 26;
  if (c >= '0' && c <= '9') return c - '0' + 52;
  if (c == '+') return 62;
  if (c == '/') return 63;
  return -1;
}

void printer_begin(int baud, int port) {
  if (printerStarted) PRINTER.end();
  printerPort = port == 1 ? &Serial1 : &Serial3;
  PRINTER.begin(baud);
  printerStarted = true;
  printHead = printCount = 0;
}

// Returns the free space left, or -1 (nothing queued) if the chunk doesn't fit yet.
int printer_write(String chunk) {
  int bytes = chunk.length() / 4 * 3;
  if (bytes > printFree()) return -1;
  uint32_t acc = 0;
  int bits = 0;
  for (unsigned int i = 0; i < chunk.length(); i++) {
    int v = b64value(chunk[i]);
    if (v < 0) continue;
    acc = (acc << 6) | v;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      printBuffer[(printHead + printCount) % PRINT_BUFFER_SIZE] = (acc >> bits) & 0xFF;
      printCount++;
    }
  }
  return printFree();
}

int printer_pending() {
  return printCount;
}

void printer_set_rate(int bytesPerSecond) {
  printRate = bytesPerSecond > 0 ? bytesPerSecond : 0;
  printAllowance = 0;
  printPacedAt = millis();
}

// ESC/POS DLE EOT 1: the printer's status byte, -1 no answer, -2 still printing.
int printer_status() {
  if (!printerStarted) return -1;
  if (printCount > 0) return -2;
  while (PRINTER.available()) PRINTER.read();
  const uint8_t query[] = { 0x10, 0x04, 0x01 };
  PRINTER.write(query, sizeof(query));
  unsigned long started = millis();
  while (millis() - started < 150)
    if (PRINTER.available()) return PRINTER.read();
  return -1;
}

void updatePrinter() {
  if (!printerStarted) return;
  int room = min(PRINTER.availableForWrite(), 4096);
  if (printRate > 0) {
    unsigned long now = millis();
    printAllowance = min(PRINT_BURST, printAllowance + (now - printPacedAt) * printRate / 1000.0f);
    printPacedAt = now;
    room = min(room, (int)printAllowance);
    printAllowance -= max(0, min(room, printCount));
  }
  while (room > 0 && printCount > 0) {
    int run = min(min(room, printCount), PRINT_BUFFER_SIZE - printHead);
    PRINTER.write(printBuffer + printHead, run);
    printHead = (printHead + run) % PRINT_BUFFER_SIZE;
    printCount -= run;
    room -= run;
  }
}

// ---------------------------------------------------------------------------
// Bridge API (called from Linux)
// ---------------------------------------------------------------------------

void setStates(std::vector<uint8_t> states) {
  size_t n = min(states.size(), (size_t)MAX_PADS);
  for (size_t i = 0; i < n; i++) padStates[i] = states[i];
  for (size_t i = n; i < MAX_PADS; i++) padStates[i] = SLOT_EMPTY;
}

// 24 bytes (8 x RGB) per Pixels module, in address order.
void setPixels(std::vector<uint8_t> rgb) {
  for (int i = 0; i < pixelsCount; i++) {
    size_t base = i * PIXELS_LEDS * 3;
    if (rgb.size() < base + PIXELS_LEDS * 3) break;
    memcpy(pixels[i].rgb, rgb.data() + base, PIXELS_LEDS * 3);
  }
}

void setPixelsBrightness(int b) {
  pixelsBrightness = constrain(b, 0, 31);
  for (int i = 0; i < pixelsCount; i++) pixels[i].dirty = true;
}

void setHoldMs(int ms) {
  holdMs = constrain(ms, 200, 3000);
}

void drawFrame(std::vector<uint8_t> frame) {
  if (frame.size() < sizeof(pendingFrame)) return;
  k_mutex_lock(&frameMutex, K_FOREVER);
  memcpy(pendingFrame, frame.data(), sizeof(pendingFrame));
  framePending = true;
  k_mutex_unlock(&frameMutex);
}

void identify(int addr) {
  uint8_t pin = 0, scratch[1];
  if (!modRead(addr, scratch, 1, &pin)) return;
  if (pin == PINSTRAP_BUTTONS) {
    flashModule(addr);
    int m = findModule(addr);
    if (m >= 0) modules[m].ledMask = 0xFF;
  }
}

void rescan() {
  topologyDirty = true;
  busReported = false;
  lastScan = 0;
}

// Every Modulino back to its factory address (general call), so they can be
// plugged back in one at a time in the order the slots should be numbered.
void resetAddresses() {
  sendAddress(0x00, 0);
  pendingTo = 0;
  moduleCount = knobCount = pixelsCount = 0;
  enrolHold = true;
  topologyDirty = true;
  Bridge.notify("enrol", 0, (int)ENROL_RESET);
}

int badReadCount() {
  return (int)badReads;
}

// ---------------------------------------------------------------------------

void setup() {
  k_mutex_init(&frameMutex);
  matrix.begin();
  matrix.setGrayscaleBits(3);
  matrix.clear();

  recoverBus();
  Wire1.begin();
  Wire1.setClock(BUS_HZ);

  Bridge.begin();
  // _safe variants run inside loop(), so they never race the I2C polling
  Bridge.provide_safe("set_states", setStates);
  Bridge.provide_safe("set_pixels", setPixels);
  Bridge.provide_safe("set_pixels_brightness", setPixelsBrightness);
  Bridge.provide_safe("set_hold_ms", setHoldMs);
  Bridge.provide_safe("rescan", rescan);
  Bridge.provide_safe("get_topology", getTopology);
  Bridge.provide_safe("reset_addresses", resetAddresses);
  Bridge.provide_safe("identify", identify);
  Bridge.provide_safe("bad_reads", badReadCount);
  Bridge.provide_safe("printer_begin", printer_begin);
  Bridge.provide_safe("printer_write", printer_write);
  Bridge.provide_safe("printer_pending", printer_pending);
  Bridge.provide_safe("printer_set_rate", printer_set_rate);
  Bridge.provide_safe("printer_status", printer_status);
  Bridge.provide("draw", drawFrame);

  memset(padStates, SLOT_EMPTY, sizeof(padStates));
}

void loop() {
  uint32_t now = millis();
  if (lastScan == 0 || now - lastScan >= SCAN_INTERVAL_MS) {
    lastScan = now ? now : 1;
    scanBus();
  }
  if (topologyDirty) {
    topologyDirty = false;
    reportTopology();
  }
  if (now - lastPoll >= POLL_INTERVAL_MS) {
    lastPoll = now;
    pollButtons(now);
    for (int ki = 0; ki < knobCount; ki++) pollKnob(ki, now);
    refreshLeds(now);
    refreshPixels();
  }
  updatePrinter();

  k_mutex_lock(&frameMutex, K_FOREVER);
  if (framePending) {
    matrix.draw(pendingFrame);
    framePending = false;
  }
  k_mutex_unlock(&frameMutex);
}
