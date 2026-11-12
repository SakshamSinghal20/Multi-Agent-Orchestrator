from app import runtime, stores, web


def test_page_cache_reuses_full_text_time_and_rechecks_public_url(monkeypatch):
    allowed = [True]
    monkeypatch.setattr(web, 'is_public', lambda url: allowed[0])
    pages = iter(['<body>' + 'alpha ' * 150 + 'omega ' * 150 + '</body>', '<body>' + 'fresh ' * 150 + '</body>'])
    monkeypatch.setattr(stores, 'fetch_http', lambda *a, **kw: next(pages))
    with runtime.research_session('page'):
        alpha = web.page_text('https://example.com', focus=['alpha'], limit=50)
        omega = web.page_text('https://example.com', focus=['omega'], limit=160)
        assert 'alpha' in alpha
        assert 'omega' in omega
        assert alpha.retrieved_at == omega.retrieved_at
        assert alpha.retrieved_at.tzinfo is not None
        assert web.page_text('https://example.com', refresh=True).startswith('fresh')
        allowed[0] = False
        import pytest
        with pytest.raises(ValueError):
            web.page_text('https://example.com')


def test_search_preserves_result_keys_and_fetch_time(monkeypatch):
    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {'results': [{'title': 'A', 'url': 'https://example.com', 'content': 'B'}]}
    monkeypatch.setattr(web.httpx, 'get', lambda *a, **kw: Response())
    with runtime.research_session('search') as session:
        first = web.search('query')
        second = web.search('query')
        assert first == [{'title': 'A', 'url': 'https://example.com', 'snippet': 'B'}]
        assert first[0].retrieved_at == second[0].retrieved_at
        assert session.snapshot()['operations']['search']['calls'] == 1
