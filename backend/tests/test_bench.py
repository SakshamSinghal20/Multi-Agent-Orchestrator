from app.bench import close, error_kind, mmlu_letter, percentile, table_values, wilson


def test_scoring_helpers():
    assert wilson(0, 0) is None
    low, high = wilson(45, 60)
    assert 0.62 < low < 0.64 and 0.84 < high < 0.86  # 75% of 60
    assert percentile([1, 2, 3, 4], 0.5) == 2.5
    assert mmlu_letter("...so the answer is (C).") == "C"
    assert mmlu_letter("Final: **B**") == "B"
    assert mmlu_letter("...\n**Answer: (H)**") == "H"
    assert mmlu_letter("...\n**Answer:** (I)") == "I"
    assert mmlu_letter("the answer is **(C)**") == "C"
    assert mmlu_letter("no letter here") is None
    assert table_values("| Group | Value |\n|---|---:|\n| HR | 87338.7 |\n| All rows | 1.23457e+06 |") == {"HR": 87338.7, "All rows": 1234570.0}
    assert close(1234570.0, 1234567.89) and not close(1234570.0, 1234567.89, 1e-9)
    assert error_kind("Rate limit reached ... tokens per day (TPD)") == "quota"
    assert error_kind("Error code: 429 tokens per minute") == "rate_limit"
    assert error_kind("Error code: 413 Request too large") == "too_large"
