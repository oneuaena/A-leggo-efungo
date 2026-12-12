from app.law_kb import get_article, has_unverified_article_reference, load_articles, search


def test_shared_statutes_stay_in_the_case_scope():
    contract = load_articles("contract_review")
    enforcement = load_articles("enforcement")
    assert len(contract) == 526
    assert len(enforcement) == 35
    assert {row["part"] for row in contract} == {"第三编合同"}
    assert {row["part"] for row in enforcement} == {"第三编执行程序"}
    assert get_article("civil-code-119", practice_area="contract_review") is None
    assert get_article("civil-proc-1", practice_area="enforcement") is None


def test_source_matches_article_including_amendment_and_supplement():
    amended = get_article("criminal-law-390", practice_area="criminal_defense")
    assert amended["effective_date"] == "2024-03-01"
    assert amended["base_source_url"] != amended["source_url"]
    assert "多次行贿或者向多人行贿" in amended["text"]
    assert not has_unverified_article_reference("《刑法》第十七条之一", "criminal_defense")
    assert has_unverified_article_reference("《行政复议法》第十七条", "criminal_defense")
    assert has_unverified_article_reference("《刑法》第十七条之九", "criminal_defense")

    articles = search(query="第1260条", statute="民法典", practice_area="civil_litigation")
    assert articles[0]["article"] == "第一千二百六十条"
