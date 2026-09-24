import threading

from app.db import init_db
from app.service import worker_loop


if __name__ == "__main__":
    init_db()
    worker_loop(threading.Event())
