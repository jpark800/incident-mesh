from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from incimesh.core.ports import LaunchQuota

DAY = date(2026, 12, 4)


def test_a_person_launches_up_to_their_own_limit(launch_quota: LaunchQuota):
    taken = [launch_quota.take("ana@example.com", DAY, 2, None) for _ in range(3)]

    assert taken == [None, None, "person"]
    assert launch_quota.take("ben@example.com", DAY, 2, None) is None


def test_everyone_shares_the_days_total(launch_quota: LaunchQuota):
    taken = [launch_quota.take(person, DAY, None, 2) for person in ("ana", "ben", "cy")]

    assert taken == [None, None, "total"]


def test_a_refused_launch_counts_for_nothing(launch_quota: LaunchQuota):
    assert launch_quota.take("ana", DAY, 1, 3) is None
    assert launch_quota.take("ana", DAY, 1, 3) == "person"
    assert launch_quota.take("ana", DAY, 1, 3) == "person"
    # Ana's refused launches didn't use up the total.
    assert launch_quota.take("ben", DAY, 1, 3) is None
    assert launch_quota.take("cy", DAY, 1, 3) is None
    assert launch_quota.take("dee", DAY, 1, 3) == "total"
    # Nor did Dee's refused launch use up her own.
    assert launch_quota.take("dee", DAY, 1, 4) is None


def test_the_persons_limit_is_named_when_both_are_reached(launch_quota: LaunchQuota):
    assert launch_quota.take("ana", DAY, 1, 1) is None

    assert launch_quota.take("ana", DAY, 1, 1) == "person"


def test_launches_without_limits_still_count(launch_quota: LaunchQuota):
    assert [launch_quota.take("ana", DAY, None, None) for _ in range(3)] == [None] * 3

    assert launch_quota.take("ana", DAY, 3, None) == "person"
    assert launch_quota.take("ben", DAY, None, 3) == "total"


def test_each_day_starts_again(launch_quota: LaunchQuota):
    assert launch_quota.take("ana", DAY, 1, 1) is None

    assert launch_quota.take("ana", DAY + timedelta(days=1), 1, 1) is None


def test_launches_at_once_never_pass_the_total(launch_quota: LaunchQuota):
    with ThreadPoolExecutor(8) as pool:
        taken = list(pool.map(lambda n: launch_quota.take(f"p{n}", DAY, None, 5), range(20)))

    assert taken.count(None) == 5
    assert taken.count("total") == 15
