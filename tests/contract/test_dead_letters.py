import time

from tests.contract.harness import DeadLettersHarness


def eventually(dead_letters: DeadLettersHarness, expected: dict[str, int]) -> dict[str, int]:
    """SQS counts are approximate and can lag, so against AWS this waits up to two minutes."""
    started = time.monotonic()
    while True:
        depths = dead_letters.dead_letters.depths()
        if depths == expected or time.monotonic() - started > 120:
            return depths
        time.sleep(5)


def test_empty_queues_hold_nothing(dead_letters: DeadLettersHarness):
    assert dead_letters.dead_letters.depths() == dict.fromkeys(dead_letters.queues, 0)


def test_each_queue_counts_its_own_messages(dead_letters: DeadLettersHarness):
    first, second = dead_letters.queues
    dead_letters.put(first)
    dead_letters.put(first)
    dead_letters.put(second)

    assert eventually(dead_letters, {first: 2, second: 1}) == {first: 2, second: 1}
