import services.vlm_service as vlm_service

def _cfg():
    return {"base_url": "http://127.0.0.1:8000/v1", "api_key": "test", "model_id": "test-model"}

def test_do_vlm_request_returns_none_on_http_error(monkeypatch):
    class MockResponse:
        status_code = 500

    class MockSession:
        def post(self, *args, **kwargs):
            return MockResponse()

    monkeypatch.setattr(vlm_service, "_get_session", lambda: MockSession())
    result = vlm_service._do_vlm_request("fakeb64", "read the temperature", _cfg())
    assert result is None

def test_do_vlm_request_returns_none_on_exception(monkeypatch):
    class MockSession:
        def post(self, *args, **kwargs):
            raise RuntimeError("boom")

    monkeypatch.setattr(vlm_service, "_get_session", lambda: MockSession())
    result = vlm_service._do_vlm_request("fakeb64", "read the temperature", _cfg())
    assert result is None

def test_do_vlm_request_returns_none_on_regex_no_match(monkeypatch):
    class MockResponse:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": "no number here"}}]}

    class MockSession:
        def post(self, *args, **kwargs):
            return MockResponse()

    monkeypatch.setattr(vlm_service, "_get_session", lambda: MockSession())
    result = vlm_service._do_vlm_request("fakeb64", "read the temperature", _cfg())
    assert result is None

def test_do_vlm_request_without_base_url_makes_no_request(monkeypatch):
    class MockSession:
        def post(self, *args, **kwargs):
            raise AssertionError("no request may be sent without a configured endpoint")

    monkeypatch.setattr(vlm_service, "_get_session", lambda: MockSession())
    for cfg in ({**_cfg(), "base_url": ""}, {k: v for k, v in _cfg().items() if k != "base_url"}):
        assert vlm_service._do_vlm_request("fakeb64", "read the temperature", cfg) is None
        assert "not configured" in vlm_service.get_last_vlm_error()

def test_do_vlm_request_without_model_makes_no_request(monkeypatch):
    class MockSession:
        def post(self, *args, **kwargs):
            raise AssertionError("no request may be sent without a configured model")

    monkeypatch.setattr(vlm_service, "_get_session", lambda: MockSession())
    for cfg in ({**_cfg(), "model_id": ""}, {k: v for k, v in _cfg().items() if k != "model_id"}):
        assert vlm_service._do_vlm_request("fakeb64", "read the temperature", cfg) is None
        assert "vlm_model_id" in vlm_service.get_last_vlm_error()

def test_do_vlm_request_parses_number(monkeypatch):
    class MockResponse:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": "36.5"}}]}

    class MockSession:
        def post(self, *args, **kwargs):
            return MockResponse()

    monkeypatch.setattr(vlm_service, "_get_session", lambda: MockSession())
    result = vlm_service._do_vlm_request("fakeb64", "read the temperature", _cfg())
    assert result == 36.5
