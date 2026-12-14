"""Check HTTP refusal handling without a live provider or wall-clock sleeps."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.news import news_fetcher as fetcher
from src.news.rss_lifecycle import capture_source_timing


@pytest.mark.parametrize('status', [401, 403, 429, 503, 301, 200])
def test_operational_headers_before_slow_body(monkeypatch, status):
    response = Mock(status_code=status)
    response.iter_content.side_effect = TimeoutError('body would block')
    if status >= 400:
        error = RuntimeError('refused')
        error.response = response
        response.raise_for_status.side_effect = error
    transport = Mock()
    transport.get.return_value = response
    parser = Mock()
    monkeypatch.setattr(fetcher, 'requests', transport)
    monkeypatch.setattr(fetcher, 'feedparser', parser)
    with capture_source_timing(True) as timing:
        timing['_bounded_operational'] = True
        with pytest.raises((RuntimeError, TimeoutError)) as caught:
            fetcher._fetch_feed('https://example.invalid/rss', 1)
    assert fetcher._failure_code(caught.value) == ('TIMEOUTERROR' if status == 200 else f'HTTP_{status}')
    assert timing['http_status'] == status
    assert timing['_response'] is response
    assert transport.get.call_args.kwargs['allow_redirects'] is False
    assert transport.get.call_args.kwargs['stream'] is True
    assert response.iter_content.call_count == int(status == 200)
    parser.parse.assert_not_called()
    # The worker completion callback owns closure.
    response.close.assert_not_called()


@pytest.mark.parametrize('status,capture_body', [(200, False), (200, True), (403, True)])
def test_bounded_success_and_explicit_raw_capture(monkeypatch, status, capture_body):
    response = Mock(status_code=status)
    response.iter_content.return_value = [b'body']
    if status == 403:
        response.raise_for_status.side_effect = RuntimeError('refused')
    capture = Mock()
    parser = Mock()
    parser.parse.return_value = SimpleNamespace(version='rss20', entries=[])
    monkeypatch.setattr(fetcher, 'requests', SimpleNamespace(get=lambda *a, **k: response))
    monkeypatch.setattr(fetcher, 'feedparser', parser)
    with capture_source_timing(True) as timing:
        timing['_bounded_operational'] = True
        if capture_body:
            timing['_raw_capture'] = capture
        if status == 403:
            with pytest.raises(RuntimeError, match='refused'):
                fetcher._fetch_feed('https://example.invalid/rss', 1)
            parser.parse.assert_not_called()
        else:
            assert fetcher._fetch_feed('https://example.invalid/rss', 1) is parser.parse.return_value
            parser.parse.assert_called_once_with(b'body')
    response.raise_for_status.assert_called_once_with()
    if capture_body:
        capture.save.assert_called_once()
        assert capture.save.call_args.args[1] == b'body'
        assert capture.save.call_args.kwargs['complete'] is True
    assert timing['_response'] is response
