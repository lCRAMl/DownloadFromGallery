"""Bot-Schutz: Erkennung von Cloudflare/RynGuard und das Warten von FlareSolverr."""

import asyncio
import json

import httpx

from core.net import fetch_text
from core.protection import (
    CLOUDFLARE, RYNGUARD, PROTECTION_WAITS_S, FlareSolverrClient, HybridClient, detect_protection,
    looks_like_rynguard,
)

# Ausschnitt der echten RynGuard-Prüfseite (christina-ricci.com/browser-check/)
RYNGUARD_PAGE = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="robots" content="noindex,nofollow"><meta name="rynguard" content="check-1">'
    "<title>Security Check</title></head><body class=\"idle\"><main><header>RynGuard</header>"
    '<h1 id="site">RynGuard Protection</h1><script>var F=["https://c7.rynguard.net"];</script>'
    "</main></body></html>"
)
CHECK_URL = "https://www.example.org/browser-check/index.html?i=ae2deeb8417a4f36&u=/photo/index.php"
GALLERY_PAGE = '<span class="catlink"><a href="index.php?cat=1">Cat One</a></span>'


def test_rynguard_page_is_detected():
    assert looks_like_rynguard(RYNGUARD_PAGE)
    assert detect_protection(200, RYNGUARD_PAGE, {}, CHECK_URL) == RYNGUARD


def test_rynguard_without_meta_is_detected_by_check_url():
    page = "<html><head><title>Security Check</title></head><body>RynGuard protects this website</body></html>"
    assert detect_protection(200, page, {}, CHECK_URL) == RYNGUARD
    assert detect_protection(200, page, {}, "https://www.example.org/photo/index.php") is None


def test_real_page_under_stale_check_url_is_not_rynguard():
    """FlareSolverr meldet nach der Prüfung noch die /browser-check/-Adresse."""
    page = GALLERY_PAGE + "<footer>Protected by RynGuard</footer>"
    assert detect_protection(200, page, {}, CHECK_URL) is None


def test_normal_page_is_not_a_protection():
    assert detect_protection(200, GALLERY_PAGE, {"server": "LiteSpeed"}, "https://x/photo/index.php") is None


def test_cloudflare_challenge_is_detected():
    page = "<html><title>Just a moment...</title></html>"
    assert detect_protection(403, page, {"cf-mitigated": "challenge"}) == CLOUDFLARE


def _fake_flaresolverr(answers, calls):
    """MockTransport: beantwortet request.get der Reihe nach mit (url, html)."""
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append(payload)
        if payload["cmd"] != "request.get":
            return httpx.Response(200, json={"status": "ok", "session": "s1"})
        url, html = answers.pop(0)
        return httpx.Response(200, json={"status": "ok", "solution": {
            "url": url, "status": 200, "response": html, "userAgent": "FS-Browser/1.0",
            "cookies": [{"name": "rg_pass", "value": "ok", "domain": "www.example.org", "path": "/"}],
            "headers": {},
        }})
    return handler


def _client_with(answers, calls) -> FlareSolverrClient:
    fs = FlareSolverrClient("http://fs.invalid/v1")
    fs._http = httpx.AsyncClient(transport=httpx.MockTransport(_fake_flaresolverr(answers, calls)))
    return fs


def test_flaresolverr_waits_until_rynguard_check_is_done():
    calls = []
    fs = _client_with([(CHECK_URL, RYNGUARD_PAGE),
                       ("https://www.example.org/photo/index.php?__fg=0123", GALLERY_PAGE)], calls)

    response = asyncio.run(fs.get("https://www.example.org/photo/index.php"))

    assert response.text == GALLERY_PAGE
    assert "waitInSeconds" not in calls[0]
    assert calls[1]["waitInSeconds"] == PROTECTION_WAITS_S[0]
    assert calls[1]["maxTimeout"] >= 60000
    assert fs.cookies["rg_pass"]["value"] == "ok"
    assert fs.session_ua == "FS-Browser/1.0"


def test_flaresolverr_without_rynguard_does_not_wait():
    calls = []
    fs = _client_with([("https://www.example.org/photo/index.php", GALLERY_PAGE)], calls)

    asyncio.run(fs.get("https://www.example.org/photo/index.php"))

    assert len(calls) == 1 and "waitInSeconds" not in calls[0]


def test_flaresolverr_gives_up_after_all_waits(reporter):
    calls = []
    answers = [(CHECK_URL, RYNGUARD_PAGE)] * (1 + len(PROTECTION_WAITS_S))
    fs = _client_with(list(answers), calls)
    fs.reporter = reporter

    response = asyncio.run(fs.get("https://www.example.org/photo/index.php"))

    assert looks_like_rynguard(response.text)
    assert [c.get("waitInSeconds") for c in calls] == [None, *PROTECTION_WAITS_S]
    assert "nicht bestanden" in reporter.texts()


def test_hybrid_client_hands_rynguard_to_flaresolverr_and_takes_over_cookies(reporter):
    calls = []
    fs = _client_with([("https://www.example.org/photo/index.php", GALLERY_PAGE)], calls)

    def site(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=RYNGUARD_PAGE, headers={"content-type": "text/html"})

    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(site)) as direct:
            headers = {"User-Agent": "profile"}
            hybrid = HybridClient(direct, fs, reporter, headers, force_via_fs=False)
            response = await hybrid.get("https://www.example.org/photo/index.php")
            return response, direct.cookies, headers

    response, cookies, headers = asyncio.run(main())

    assert response.text == GALLERY_PAGE
    assert cookies.get("rg_pass", domain="www.example.org") == "ok"
    assert headers["User-Agent"] == "FS-Browser/1.0"
    assert "RynGuard-Schutz erkannt" in reporter.texts()


def test_fetch_text_reports_rynguard_with_hint(reporter):
    def site(request: httpx.Request) -> httpx.Response:
        if "browser-check" not in request.url.path:
            return httpx.Response(302, headers={"location": CHECK_URL})
        return httpx.Response(200, text=RYNGUARD_PAGE)

    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(site)) as client:
            return await fetch_text(client, "https://www.example.org/photo/index.php", {}, reporter)

    assert asyncio.run(main()) is None
    assert "RynGuard-Schutz erkannt" in reporter.texts()
    assert "FlareSolverr" in reporter.texts()


# Ausschnitt einer Cloudflare-Prüfseite, wie sie ein deutscher Browser bekommt
# (margotsource.net) – FlareSolverr erkennt sie nicht am Titel.
CLOUDFLARE_DE = (
    "<!DOCTYPE html><html lang=\"de-DE\"><head><title>Nur einen Moment…</title></head><body>"
    "<div class=\"cf-turnstile\"></div><noscript>Enable JavaScript and cookies to continue</noscript>"
    "<script>window._cf_chl_opt={cvId: '3'};</script></body></html>"
)


def test_german_cloudflare_page_is_detected():
    assert detect_protection(200, CLOUDFLARE_DE, {}, "https://margot.example/gallery/index.php") == CLOUDFLARE


def test_flaresolverr_waits_for_cloudflare_it_did_not_detect(reporter):
    calls = []
    url = "https://margot.example/gallery/index.php"
    fs = _client_with([(url, CLOUDFLARE_DE), (url, GALLERY_PAGE)], calls)
    fs.reporter = reporter

    response = asyncio.run(fs.get(url))

    assert response.text == GALLERY_PAGE
    assert [c.get("waitInSeconds") for c in calls] == [None, PROTECTION_WAITS_S[0]]
    assert "Cloudflare-Prüfung bestanden" in reporter.texts()


def test_hint_with_flaresolverr_does_not_ask_to_start_it():
    from core.protection import protection_hint

    assert "muss FlareSolverr laufen" in protection_hint(CLOUDFLARE)
    assert "muss FlareSolverr laufen" not in protection_hint(CLOUDFLARE, with_flaresolverr=True)


def test_client_hints_follow_the_user_agent():
    from core.protection import align_client_hints

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/153.0.0.0 Safari/537.36",
               "sec-ch-ua": '"Chromium";v="124"', "sec-ch-ua-platform": '"macOS"'}
    align_client_hints(headers)
    assert '"Google Chrome";v="153"' in headers["sec-ch-ua"]
    assert headers["sec-ch-ua-platform"] == '"Windows"'

    firefox = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; rv:125.0) Gecko/20100101 Firefox/125.0",
               "sec-ch-ua": "x", "sec-ch-ua-platform": "y"}
    align_client_hints(firefox)
    assert "sec-ch-ua" not in firefox and "sec-ch-ua-platform" not in firefox
