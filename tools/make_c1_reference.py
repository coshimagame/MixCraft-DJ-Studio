"""Write a quiet, short L/R identification WAV. Never open or play a device."""
import argparse
import math
from pathlib import Path
import struct
import wave

RATE = 44100
FRAMES = 6 * RATE


def write_reference(path):
    """Six seconds, one left pulse and two right pulses, 40 ms fades."""
    data = bytearray(FRAMES * 4)
    fade = RATE // 25
    length = RATE // 2
    for second, channel, frequency in ((1, 0, 440), (3, 1, 660), (4, 1, 660)):
        for i in range(length):
            edge = min(i, length - 1 - i, fade)
            envelope = (1 - math.cos(math.pi * edge / fade)) / 2
            sample = round(1000 * envelope * math.sin(math.tau * frequency * i / RATE))
            struct.pack_into('<h', data, (second * RATE + i) * 4 + channel * 2, sample)
    with Path(path).open('xb') as dest, wave.open(dest, 'wb') as wav:
        wav.setparams((2, 2, RATE, FRAMES, 'NONE', 'not compressed'))
        wav.writeframes(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('new_wav', type=Path)
    args = parser.parse_args()
    if args.new_wav.suffix.lower() != '.wav':
        parser.error('Expected a new .wav file')
    write_reference(args.new_wav)
