#!/usr/bin/env bash
set -u
printf '系统和时间\n'
uname -smr
date --iso-8601=seconds
hostname -I
printf '\nUSB 视频\n'
if command -v v4l2-ctl >/dev/null; then
  v4l2-ctl --list-devices
fi
for path in /dev/v4l/by-id/*; do
  if [[ -e "$path" ]]; then
    ls -l "$path"
  fi
done
printf '\nGPIO / I²C / PWM / 串口\n'
if command -v gpiodetect >/dev/null; then
  gpiodetect
fi
for path in /dev/gpiochip* /dev/i2c-* /sys/class/pwm/pwmchip* /dev/serial/by-id/* /dev/ttyUSB* /dev/ttyACM*; do
  if [[ -e "$path" ]]; then
    ls -ld "$path"
  fi
done
if command -v i2cdetect >/dev/null; then
  i2cdetect -l
fi
printf '\nHDMI\n'
grep -H . /sys/class/drm/card*-HDMI-A-*/status 2>/dev/null || true
