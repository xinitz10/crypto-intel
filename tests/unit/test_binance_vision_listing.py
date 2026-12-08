import httpx

from crypto_intel.data.connectors.binance_vision_listing import BinanceVisionLister

S3 = "http://s3.amazonaws.com/doc/2006-03-01/"


def _page(prefixes: list[str], truncated: bool, marker: str = "") -> str:
    body = "".join(f"<CommonPrefixes><Prefix>{p}</Prefix></CommonPrefixes>" for p in prefixes)
    next_marker = f"<NextMarker>{marker}</NextMarker>" if marker else ""
    flag = "true" if truncated else "false"
    return (
        f'<ListBucketResult xmlns="{S3}"><IsTruncated>{flag}</IsTruncated>'
        f"{next_marker}{body}</ListBucketResult>"
    )


def test_follows_pagination_and_retries_server_errors() -> None:
    calls: list[str] = []
    base = "data/spot/monthly/klines/"

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params.get("marker", ""))
        if len(calls) == 1:
            return httpx.Response(503)  # transient failure: must be retried
        if "marker" not in request.url.params:
            return httpx.Response(
                200, text=_page([f"{base}AAAUSDT/"], truncated=True, marker=f"{base}AAAUSDT/")
            )
        return httpx.Response(200, text=_page([f"{base}BBBUSDT/"], truncated=False))

    lister = BinanceVisionLister(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        list_url="https://list.test/bucket",
        backoff_seconds=0,
    )
    assert lister.spot_kline_symbols() == ["AAAUSDT", "BBBUSDT"]
    assert calls == ["", "", f"{base}AAAUSDT/"]
