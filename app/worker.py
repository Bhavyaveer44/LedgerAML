"""AML worker. Run as a separate process:  python -m app.worker"""
import time

from . import aml
from .db import pool


def run_forever(interval: float = 1.0) -> None:
    pool.open()
    print("AML worker started (Ctrl+C to stop)")
    try:
        while True:
            n = aml.process_batch()
            if n:
                print(f"processed {n} event(s)")
            else:
                time.sleep(interval)  # nothing pending: wait, then poll again
    except KeyboardInterrupt:
        pass
    finally:
        pool.close()


if __name__ == "__main__":
    run_forever()
