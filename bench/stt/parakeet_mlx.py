"""Parakeet on the GPU (MLX), the engine's old speech path. Usage: parakeet_mlx.py MODEL_ID > out.tsv"""
import glob, sys, time, wave, numpy as np
from voxdom.speech.stt import STT
import os
d=os.path.join(os.path.dirname(os.path.abspath(__file__)), "clips/")
s=STT(sys.argv[1]); s.warm()
for f in sorted(glob.glob(d+"c*.wav"), key=lambda p:int(p.split('/c')[-1][:-4])):
    w=wave.open(f); a=np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
    t=time.perf_counter(); txt=s._run(a); ms=(time.perf_counter()-t)*1000
    print(f"{f.split('/')[-1]}\t{ms:.0f}\t{txt}")
