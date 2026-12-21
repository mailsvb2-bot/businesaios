from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from runtime.platform.delivery_state import DeliveryState


def test_concurrent_database_wrappers_do_not_cross(tmp_path):
    states = [DeliveryState(tmp_path / f"{i}.db") for i in range(2)]
    barrier = Barrier(2)
    def run(i):
        barrier.wait(timeout=10)
        for n in range(20):
            states[i].mark_delivered(str(n), external_id=str(i))
            assert states[i].get_receipt(str(n))["external_id"] == str(i)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(run, range(2)))
