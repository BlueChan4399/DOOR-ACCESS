#include <Arduino.h>
#include <MFRC522.h>
#include <SPI.h>

// Classic ESP32-WROOM DevKit. Change the pin map for other ESP32 models.
constexpr uint8_t PIN_SCK = 18;
constexpr uint8_t PIN_MISO = 19;
constexpr uint8_t PIN_MOSI = 23;
constexpr uint8_t PIN_CS = 21;
constexpr uint8_t PIN_RST = 22;
constexpr unsigned long SERIAL_BAUD = 115200;

MFRC522 reader(PIN_CS, PIN_RST);

void setup() {
  Serial.begin(SERIAL_BAUD);
  SPI.begin(PIN_SCK, PIN_MISO, PIN_MOSI, PIN_CS);
  reader.PCD_Init();
  const byte version = reader.PCD_ReadRegister(MFRC522::VersionReg);
  if (version == 0x00 || version == 0xff) {
    Serial.println(F("STATUS: CHECK_RC522_WIRING"));
  } else {
    Serial.println(F("STATUS: READY"));
  }
}

void loop() {
  if (!reader.PICC_IsNewCardPresent() || !reader.PICC_ReadCardSerial()) {
    delay(25);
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
  delay(50);
}
