import mlx.core as mx, time, sys
# Keeps the GPU as busy as the model reading a screen does, for N seconds.
a = mx.random.normal((4096, 4096)).astype(mx.float16); end = time.time() + float(sys.argv[1])
while time.time() < end:
    b = a
    for _ in range(8): b = b @ a
    mx.eval(b)
