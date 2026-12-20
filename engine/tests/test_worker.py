import threading
import time

from voxdom.brain.llm import MLXWorker


def test_urgent_work_runs_between_chunks_of_long_work():
    # The final transcription waited ~6 s behind the screen read-ahead started at key-down.
    w = MLXWorker()
    order, started = [], threading.Event()

    def long_job():
        started.set()
        for i in range(10):
            time.sleep(0.05)          # one chunk
            order.append(f"chunk{i}")
            w.yield_now()

    long = w.submit(long_job)
    started.wait(1)
    urgent = w.submit_urgent(lambda: order.append("stt") or "hello")
    assert urgent.result(1) == "hello"
    long.result(2)
    assert order.index("stt") < order.index("chunk9")


def test_urgent_work_runs_when_the_thread_is_idle():
    w = MLXWorker()
    assert w.submit_urgent(lambda: 42).result(1) == 42
