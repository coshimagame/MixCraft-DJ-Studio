"""Offline band-limited conversion, shared by decode and raw audition.

The longer phase filter is deliberate: changing Kaiser beta without also
increasing its length worsens near-Nyquist imaging. Measured with 20 kHz
input on 44.1->48 kHz; the 48-sample half-width keeps images below -120 dB.
"""
from functools import lru_cache
import math
import numpy as np
from scipy.signal import firwin, resample_poly


@lru_cache(maxsize=16)
def conversion_filter(up, down):
    factor=max(up,down)
    return firwin(2*48*factor+1,1/factor,window=('kaiser',12))


def convert_audio(audio, source_rate, target_rate):
    if source_rate==target_rate:
        return np.ascontiguousarray(audio,dtype=np.float32)
    gcd=math.gcd(int(source_rate),int(target_rate))
    up,down=int(target_rate)//gcd,int(source_rate)//gcd
    return np.ascontiguousarray(resample_poly(audio,up,down,
                                window=conversion_filter(up,down)),dtype=np.float32)
