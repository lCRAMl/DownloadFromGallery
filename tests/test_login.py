"""Anmeldung an der Gallery – nur wenn sie verlangt wird, Abbruch bei falschen Zugangsdaten."""

import asyncio
import json
from urllib.parse import parse_qs

import httpx

from core.login import has_login_form, needs_login, parse_login_form
from core.protection import FlareSolverrClient
from core.runner import download_albums, load_structure
from tests.test_downloader import settings_for

LOGIN_PAGE = (
    '<form action="login.php?referer=index.php" method="post" name="loginbox">'
    '<input type="text" name="username"><input type="password" name="password">'
    '<input name="remember_me" type="checkbox" value="1">'
    '<input type="hidden" name="form_token" value="tok123">'
    '<input name="submitted" type="submit" value="Anmeldung (Login)"></form>'
)


# ---- Erkennen -----------------------------------------------------------------

def test_redirect_to_login_page_needs_login():
    assert needs_login(200, LOGIN_PAGE, "https://x/g/login.php?referer=index.php", "https://x/g/index.php")


def test_explicitly_requested_login_page_is_not_a_demand():
    assert not needs_login(200, LOGIN_PAGE, "https://x/g/login.php", "https://x/g/login.php")


def test_permission_text_with_login_form_needs_login():
    page = "<p>Sie haben keine Berechtigung, um diese Seite zu sehen.</p>" + LOGIN_PAGE
    assert needs_login(200, page, "https://x/g/displayimage.php?pid=1", "https://x/g/displayimage.php?pid=1")
    assert needs_login(403, LOGIN_PAGE, "https://x/g/thumbnails.php?album=3", "https://x/g/thumbnails.php?album=3")


def test_sidebar_login_box_alone_does_not_need_login():
    page = "<h1>Galerie</h1><a href='index.php?cat=1'>Kategorie</a>" + LOGIN_PAGE
    assert not needs_login(200, page, "https://x/g/index.php", "https://x/g/index.php")
    assert not needs_login(200, "<p>keine Berechtigung</p>", "https://x/g/index.php", "https://x/g/index.php")


def test_submit_button_instead_of_input_is_sent():
    """morena-baccarin.org: <input type=submit> auskommentiert, abgeschickt wird per <button>.
    Ohne "submitted" wertet Coppermine die Anmeldung nicht aus."""
    page = (
        '<form action="login.php?referer=" method="post" name="loginbox">'
        '<input type="text" name="username"><input type="password" name="password">'
        '<input name="remember_me" type="checkbox" value="1">'
        '<!--<input name="submitted" type="submit" class="button" value="Login" />-->'
        '<button type="submit" class="button" name="submitted" value="OK">OK</button>'
        '<button type="submit" name="cancel" value="1">Abbrechen</button></form>'
    )
    form = parse_login_form(page, "https://x/g/login.php")
    assert form.fields == {"remember_me": "1", "submitted": "OK"}      # nur der erste Knopf, wie ein Browser


def test_form_fields_like_a_browser():
    page = (
        '<form action="login.php" method="post">'
        '<input type="text" name="user"><input type="password" name="pw">'
        '<input type="checkbox" name="keep">'
        '<input type="radio" name="lang" value="de" checked><input type="radio" name="lang" value="en">'
        '<select name="theme"><option value="a">A</option><option value="b" selected>B</option></select>'
        '<input type="hidden" name="disabled_one" value="x" disabled>'
        '<input type="reset" name="r" value="weg"><input type="submit" name="go" value="Los"></form>'
    )
    form = parse_login_form(page, "https://x/")
    assert (form.user_field, form.password_field) == ("user", "pw")
    assert form.fields == {"keep": "on", "lang": "de", "theme": "b", "go": "Los"}


def test_login_form_is_read_with_hidden_fields():
    form = parse_login_form(LOGIN_PAGE, "https://x/g/login.php")
    assert form.action == "https://x/g/login.php?referer=index.php"
    assert (form.user_field, form.password_field) == ("username", "password")
    assert form.fields == {"remember_me": "1", "form_token": "tok123", "submitted": "Anmeldung (Login)"}
    assert has_login_form(LOGIN_PAGE)
    assert parse_login_form("<p>kein Formular</p>", "https://x/") is None


# ---- Ende zu Ende gegen den Testserver ------------------------------------------

def _load(gallery, tmp_path, reporter, **kw):
    settings = settings_for(gallery.index_url, tmp_path, **kw)
    return settings, asyncio.run(load_structure(settings, reporter, asyncio.Event()))


def test_members_only_gallery_loads_after_login(gallery, reporter, tmp_path):
    gallery.login_required = True
    gallery.login_users = {"rudi": "geheim"}

    settings, albums = _load(gallery, tmp_path, reporter, login_user="rudi", login_password="geheim")

    assert [a.name for a in albums] == ["Album One"]
    assert gallery.requests["POST login.php"] == 1
    assert gallery.last_login_form["form_token"] == "tok123"          # verstecktes Feld mitgeschickt
    assert gallery.last_login_form["remember_me"] == "1"
    assert "Angemeldet als „rudi“" in reporter.texts()

    asyncio.run(download_albums(settings, albums, reporter, asyncio.Event()))
    assert len(list((tmp_path / "Cat One" / "Album One").glob("*.jpg"))) == 6


def test_login_with_button_theme(gallery, reporter, tmp_path):
    gallery.login_required = True
    gallery.login_button_theme = True
    gallery.login_users = {"mitglied": "geheim123"}

    _settings, albums = _load(gallery, tmp_path, reporter, login_user="mitglied", login_password="geheim123")

    assert [a.name for a in albums] == ["Album One"]
    assert gallery.last_login_form["submitted"] == "OK"


def test_wrong_password_aborts_the_run(gallery, reporter, tmp_path):
    gallery.login_required = True
    gallery.login_users = {"rudi": "geheim"}

    _settings, albums = _load(gallery, tmp_path, reporter, login_user="rudi", login_password="falsch")

    assert albums == []
    aborts = reporter.names("abort")
    assert len(aborts) == 1 and "Anmeldung fehlgeschlagen" in aborts[0][1]
    assert "Benutzername oder Passwort falsch" in aborts[0][1]
    assert gallery.requests["POST login.php"] == 1                    # nicht endlos wiederholt


def test_without_credentials_only_a_hint(gallery, reporter, tmp_path):
    gallery.login_required = True

    _settings, albums = _load(gallery, tmp_path, reporter)

    assert albums == []
    assert not reporter.names("abort")
    hints = [e for e in reporter.names("warning") if "verlangt für diese Seite eine Anmeldung" in e[1]]
    assert len(hints) == 1
    assert gallery.requests["POST login.php"] == 0


def test_no_login_when_the_gallery_does_not_ask(gallery, reporter, tmp_path):
    """Nur wenn nötig: ausgefüllte Felder allein lösen keine Anmeldung aus."""
    _settings, albums = _load(gallery, tmp_path, reporter, login_user="rudi", login_password="geheim")

    assert [a.name for a in albums] == ["Album One"]
    assert gallery.requests["POST login.php"] == 0
    assert gallery.requests["/gallery/login.php"] == 0


# ---- FlareSolverr: Anmeldung im Browser -----------------------------------------

def test_flaresolverr_posts_the_form_in_its_browser_session():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append(payload)
        return httpx.Response(200, json={"status": "ok", "solution": {
            "url": payload["url"], "status": 200, "response": "ok", "headers": {}, "cookies": [],
        }})

    fs = FlareSolverrClient("http://fs.invalid/v1")
    fs.session_id = "s1"
    fs._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    asyncio.run(fs.post("https://x/g/login.php?referer=index.php",
                        {"username": "rudi", "password": "ge heim&", "form_token": "t"}))

    assert calls[0]["cmd"] == "request.post"
    assert calls[0]["session"] == "s1"
    assert parse_qs(calls[0]["postData"]) == {"username": ["rudi"], "password": ["ge heim&"], "form_token": ["t"]}
