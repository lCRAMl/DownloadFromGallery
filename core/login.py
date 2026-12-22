# login.py
#
# Anmeldung an der Gallery – nur wenn sie verlangt wird.
#
# Benutzername und Passwort stehen im Reiter Proxy, sind beim Start leer und
# werden nirgends gespeichert. LoginClient sitzt vor dem Client, der die
# HTML-Seiten lädt (httpx direkt oder HybridClient mit FlareSolverr). Er
# lässt jede Seite durch, bis eine die Anmeldung verlangt:
#
#   - Coppermine leitet auf login.php um (Gallery nur für Mitglieder), oder
#   - die Seite zeigt das Anmeldeformular zusammen mit "keine Berechtigung"
#     bzw. HTTP 401/403 (Album oder Vollbild nur für Mitglieder).
#
# Dann meldet er sich einmal an – über denselben Client, damit die Sitzung
# dort ankommt, wo die Seiten geladen werden (im Vollmodus also in
# FlareSolverrs Browser) – und lädt die Seite neu.
#
#   - Felder leer: einmal ein Hinweis, sonst alles wie ohne Anmeldung.
#   - Anmeldung scheitert: LoginFailed, der Lauf bricht ab. Mit falschen
#     Zugangsdaten käme ohnehin keine Struktur zustande.

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlparse

from core.parsing import make_soup

if TYPE_CHECKING:
    from core.models import Reporter

# So oft darf sich ein Lauf anmelden (die Sitzung kann zwischendurch
# ablaufen); öfter heißt: die Gallery nimmt die Anmeldung nicht an.
MAX_LOGINS = 3

# Texte, mit denen Coppermine (englisch/deutsch) sagt, dass eine Seite nur
# für angemeldete Benutzer ist. Nur zusammen mit einem Anmeldeformular.
LOGIN_REQUIRED_PHRASES = (
    "permission to access this page",
    "need to register/login",
    "need to be logged in",
    "must be logged in",
    "access denied",
    "keine berechtigung",
    "registrieren/anmelden",
    "müssen angemeldet",
    "müssen sie sich anmelden",
    "zugriff verweigert",
)

_PASSWORD_INPUT = re.compile(r"<input[^>]+type\s*=\s*[\"']?password", re.IGNORECASE)


class LoginFailed(Exception):
    """Die Anmeldung an der Gallery hat nicht geklappt – der Lauf bricht ab."""


def is_login_url(url: str) -> bool:
    return urlparse(str(url)).path.lower().endswith("login.php")


def has_login_form(html: str) -> bool:
    """Steht auf der Seite ein Anmeldeformular (Passwortfeld, Ziel login.php)?"""
    return bool(_PASSWORD_INPUT.search(html)) and "login.php" in html.lower()


def needs_login(status: int, html: str, final_url: str, requested_url: str) -> bool:
    """Verlangt diese Antwort eine Anmeldung?

    Nicht für login.php selbst, wenn man sie ausdrücklich angefragt hat.
    """
    if is_login_url(requested_url):
        return False
    if is_login_url(final_url):
        return True                  # umgeleitet: Gallery nur für Mitglieder
    if not has_login_form(html or ""):
        return False
    if status in (401, 403):
        return True
    lower = html.lower()
    return any(phrase in lower for phrase in LOGIN_REQUIRED_PHRASES)


@dataclass
class LoginForm:
    action: str                      # Ziel des Formulars (absolute URL)
    fields: dict[str, str]           # alle Felder außer Benutzername/Passwort
    user_field: str
    password_field: str


def parse_login_form(html: str, page_url: str) -> LoginForm | None:
    """Liest das Anmeldeformular aus: Ziel, versteckte Felder (etwa ein
    Sicherheits-Token neuerer Coppermine-Versionen), Namen der Felder.

    Die Felder werden so zusammengestellt, wie ein Browser sie abschickt –
    auch der Knopf, mit dem man abschickt: Coppermine wertet die Anmeldung
    nur aus, wenn sein Name (meist "submitted") dabei ist. Manche Themes
    nehmen dafür statt <input type="submit"> ein <button>
    (morena-baccarin.org); auskommentierte Felder zählen nicht.
    """
    soup = make_soup(html)
    for form in soup.find_all("form"):
        password = form.find("input", attrs={"type": re.compile("^password$", re.I)})
        if password is None or not password.get("name"):
            continue
        user = None
        for field in form.find_all("input"):
            kind = (field.get("type") or "text").lower()
            if kind in ("text", "email") and field.get("name"):
                user = field
                break
        if user is None:
            continue
        action = urljoin(page_url, form.get("action") or page_url)
        return LoginForm(action, _form_fields(form, user, password), user["name"], password["name"])
    return None


def _form_fields(form, user, password) -> dict[str, str]:
    """Die übrigen Felder des Formulars, wie ein Browser sie beim Abschicken mitgibt."""
    fields: dict[str, str] = {}
    pressed = False                           # nur der eine gedrückte Knopf geht mit
    for field in form.find_all(["input", "button", "select", "textarea"]):
        name = field.get("name")
        if not name or field is user or field is password or field.has_attr("disabled"):
            continue
        tag = field.name
        kind = (field.get("type") or ("submit" if tag == "button" else "text")).lower()
        if tag == "button" or kind in ("submit", "image", "reset"):
            if kind in ("submit", "image") and not pressed:
                fields[name] = field.get("value") or ""
                pressed = True
        elif kind == "checkbox":
            fields[name] = field.get("value") or "on"     # "angemeldet bleiben" an
        elif kind == "radio":
            if field.has_attr("checked"):
                fields[name] = field.get("value") or "on"
        elif tag == "select":
            option = field.find("option", selected=True) or field.find("option")
            if option is not None:
                fields[name] = option.get("value", option.get_text(strip=True))
        elif tag == "textarea":
            fields[name] = field.get_text()
        elif kind not in ("file",):
            fields[name] = field.get("value") or ""       # hidden, text …
    return fields


class LoginClient:
    """Lädt Seiten wie der eingepackte Client und meldet sich an, sobald eine
    Seite es verlangt. Alles andere (head, refresh, fs …) reicht er durch."""

    def __init__(self, inner, username: str, password: str, reporter: Reporter, headers: dict) -> None:
        self._inner = inner
        self.username = username.strip()
        self.password = password
        self.reporter = reporter
        self.headers = headers
        self._lock = asyncio.Lock()
        self._logins = 0
        self._last_login = float("-inf")
        self._hinted = False

    def __getattr__(self, name: str):
        return getattr(self._inner, name)

    @property
    def has_credentials(self) -> bool:
        return bool(self.username and self.password)

    async def get(self, url: str, **kwargs):
        response = await self._inner.get(url, **kwargs)
        if not needs_login(response.status_code, response.text, str(response.url), url):
            return response

        if not self.has_credentials:
            if not self._hinted:
                self._hinted = True
                self.reporter.warning(
                    "  🔒 Die Gallery verlangt für diese Seite eine Anmeldung – Benutzername und "
                    "Passwort im Reiter Proxy eintragen, sonst fehlt, was nur Mitglieder sehen."
                )
            return response

        await self._login(url, response)
        response = await self._inner.get(url, **kwargs)
        if needs_login(response.status_code, response.text, str(response.url), url):
            raise LoginFailed(
                f"Die Gallery hat die Anmeldung als „{self.username}“ angenommen, verlangt für "
                f"{url.split('?')[0]} aber weiterhin eine – fehlen dem Benutzer die Rechte?"
            )
        return response

    async def _login(self, url: str, response) -> None:
        async with self._lock:
            # Ein anderer Worker hat sich gerade angemeldet: nur neu laden
            if time.monotonic() - self._last_login < 5:
                return
            if self._logins >= MAX_LOGINS:
                raise LoginFailed(
                    f"Die Gallery verlangt nach {MAX_LOGINS} Anmeldungen immer wieder eine neue."
                )
            self._logins += 1
            self.reporter.info(f"  🔑 Die Gallery verlangt eine Anmeldung – melde an als „{self.username}“ …")

            # Wurde auf login.php umgeleitet, steht das Formular schon da
            if is_login_url(str(response.url)) and has_login_form(response.text):
                page_url, html = str(response.url), response.text
            else:
                page_url = urljoin(url, "login.php")
                page = await self._inner.get(page_url, headers=self.headers)
                html = page.text
            form = parse_login_form(html, page_url)
            if form is None:
                raise LoginFailed(f"Kein Anmeldeformular auf {page_url.split('?')[0]} gefunden.")

            data = {**form.fields, form.user_field: self.username, form.password_field: self.password}
            result = await self._inner.post(
                form.action, data=data, headers={**self.headers, "Referer": page_url},
            )
            if has_login_form(result.text) and "logout.php" not in result.text.lower():
                raise LoginFailed(
                    f"Anmeldung als „{self.username}“ abgelehnt – Benutzername oder Passwort falsch?"
                )
            self._last_login = time.monotonic()
            self.reporter.info(f"  ✓ Angemeldet als „{self.username}“")
