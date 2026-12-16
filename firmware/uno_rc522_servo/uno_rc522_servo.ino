#include <Arduino.h>
#include <MFRC522.h>
#include <SPI.h>
#include <Servo.h>

// Uno R3 hardware SPI. The RC522 requires 3.3 V logic.
constexpr uint8_t PIN_CS = 10;
constexpr uint8_t PIN_RST = 9;
constexpr uint8_t PIN_SERVO = 6;
constexpr unsigned long SERIAL_BAUD = 115200;
constexpr unsigned long LINK_TIMEOUT_MS = 3000;
constexpr uint16_t MIN_PULSE_US = 500;
constexpr uint16_t MAX_PULSE_US = 2500;

MFRC522 reader(PIN_CS, PIN_RST);
Servo servo;
bool readerEnabled = false;
bool readerReady = false;
uint16_t homePulse = 0;
uint16_t activePulse = 0;
unsigned long lastHostAt = 0;
char lastAck[9] = "";
char buffer[64];
size_t buffered = 0;
bool tooLong = false;

void setPulse(uint16_t microseconds) {
  if (!servo.attached()) {
    servo.attach(PIN_SERVO, MIN_PULSE_US, MAX_PULSE_US);
  }
  servo.writeMicroseconds(microseconds);
  activePulse = microseconds;
}

void disablePulse() {
  if (servo.attached()) {
    servo.detach();
    pinMode(PIN_SERVO, OUTPUT);
    digitalWrite(PIN_SERVO, LOW);
    activePulse = 0;
  }
}

void acknowledge(const char* id) {
  Serial.print(F("ACK:"));
  Serial.println(id);
}

void reject(const char* id) {
  Serial.print(F("ERR:"));
  Serial.println(id);
}

void enableReader() {
  if (readerEnabled) {
    return;
  }
  SPI.begin();
  reader.PCD_Init();
  const byte version = reader.PCD_ReadRegister(MFRC522::VersionReg);
  readerReady = version != 0x00 && version != 0xff;
  readerEnabled = true;
}

void disableReader() {
  if (!readerEnabled) {
    return;
  }
  SPI.end();
  const uint8_t spiPins[] = { PIN_RST, PIN_CS, MOSI, MISO, SCK };
  for (const uint8_t pin : spiPins) {
    digitalWrite(pin, LOW);
    pinMode(pin, INPUT);
  }
  readerEnabled = false;
  readerReady = false;
}

void handleLine(char* line) {
  if (strcmp(line, "HELLO") == 0) {
    disableReader();
    lastHostAt = millis();
    Serial.println(F("BRIDGE:2:IDLE"));
    return;
  }
  if (strcmp(line, "HELLO:RFID") == 0) {
    enableReader();
    lastHostAt = millis();
    Serial.println(readerReady ? F("BRIDGE:2:READY") : F("BRIDGE:2:NO_READER"));
    return;
  }

  char* id = strchr(line, ':');
  if (id == nullptr) {
    return;
  }
  *id++ = '\0';
  char* value = strchr(id, ':');
  if (value == nullptr) {
    return;
  }
  *value++ = '\0';
  if (strlen(id) != 8 || strspn(id, "0123456789ABCDEF") != 8) {
    return;
  }
  if (strcmp(id, lastAck) == 0) {
    acknowledge(id);
    return;
  }
  if (*value == '\0' || strspn(value, "0123456789") != strlen(value) || strlen(value) > 4) {
    reject(id);
    return;
  }
  const unsigned long pulse = strtoul(value, nullptr, 10);
  if (strcmp(line, "OFF") == 0 && pulse == 0) {
    disablePulse();
  } else if (pulse < MIN_PULSE_US || pulse > MAX_PULSE_US) {
    reject(id);
    return;
  } else if (strcmp(line, "HOME") == 0) {
    homePulse = pulse;
  } else if (strcmp(line, "PULSE") == 0 && homePulse != 0) {
    setPulse(pulse);
  } else {
    reject(id);
    return;
  }

  memcpy(lastAck, id, sizeof(lastAck));
  lastHostAt = millis();
  acknowledge(id);
}

void readSerial() {
  while (Serial.available() > 0) {
    const char c = Serial.read();
    if (c == '\r' || c == '\n') {
      if (!tooLong && buffered) {
        buffer[buffered] = '\0';
        handleLine(buffer);
      }
      buffered = 0;
      tooLong = false;
    } else if (c >= 32 && c < 127 && buffered < sizeof(buffer) - 1) {
      buffer[buffered++] = c;
    } else {
      tooLong = true;
    }
  }
}

void readCard() {
  if (!readerReady || !reader.PICC_IsNewCardPresent() || !reader.PICC_ReadCardSerial()) {
    return;
  }
  if (reader.uid.size >= 4 && reader.uid.size <= 10) {
    static const char HEX_DIGITS[] = "0123456789ABCDEF";
    char encoded[21];
    for (byte index = 0; index < reader.uid.size; ++index) {
      const byte value = reader.uid.uidByte[index];
      encoded[2 * index] = HEX_DIGITS[value >> 4];
      encoded[2 * index + 1] = HEX_DIGITS[value & 0x0f];
    }
    encoded[2 * reader.uid.size] = '\0';
    Serial.print(F("UID:"));
    Serial.println(encoded);
  }
  reader.PICC_HaltA();
  reader.PCD_StopCrypto1();
}

void setup() {
  Serial.begin(SERIAL_BAUD);
  pinMode(PIN_SERVO, OUTPUT);
  digitalWrite(PIN_SERVO, LOW);
}

void loop() {
  readSerial();
  if (millis() - lastHostAt >= LINK_TIMEOUT_MS) {
    disableReader();
    if (servo.attached() && homePulse && activePulse != homePulse) {
      setPulse(homePulse);
    }
  }
  readCard();
  delay(15);
}
