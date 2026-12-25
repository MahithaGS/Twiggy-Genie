"""The eval judge may only excuse "we don't have that" when the dataset really has nothing. Check it against the data."""
from evals import run_evals as E

INTENT = {i["id"]: i for i in E.INTENTS}


def test_honest_nothing_is_recognised_from_the_data():
    assert E.nothing_matches(INTENT[5])      # no paneer biryani in Pune
    assert E.nothing_matches(INTENT[20])     # no open dessert dishes in Mumbai
    assert E.nothing_matches(INTENT[24])     # every vegetarian Chinese dish in Chennai has soy


def test_judge_does_not_excuse_requests_the_data_can_serve():
    for k in (1, 2, 7, 12, 13):
        assert not E.nothing_matches(INTENT[k]), k
