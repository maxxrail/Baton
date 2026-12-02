"""Security headers on every response.

- A Content-Security-Policy that only allows the app's own scripts. Styles allow inline
  because React and Mermaid set `style` attributes; there is no inline *script* anywhere.
- Framing: the widget (`/widget`) is meant to be embedded in a store's pages, so its
  `frame-ancestors` is `WIDGET_FRAME_ANCESTORS` (default `*`; set it to the store's origin in
  production). Everything else, the console included, can't be framed at all (clickjacking).
- `Strict-Transport-Security` once the app is served over https.
- `nosniff`, a strict referrer policy, no camera/microphone/geolocation, and `no-store` on
  operator API responses so console data isn't left in shared caches.
"""

from baton.config import Settings

_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; object-src 'none'; "
    "base-uri 'self'; form-action 'self'; frame-src 'self'; frame-ancestors {ancestors}"
)
_PRIVATE_PREFIXES = ("/ops", "/conversations", "/watchtower", "/insights", "/aops")


def is_widget(path: str) -> bool:
    return path == "/widget" or path.startswith("/widget/")


def security_headers(settings: Settings, path: str, https: bool) -> dict[str, str]:
    widget = is_widget(path)
    ancestors = (settings.widget_frame_ancestors.strip() or "'none'") if widget else "'none'"
    headers = {
        "Content-Security-Policy": _CSP.format(ancestors=ancestors),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
        "Cross-Origin-Opener-Policy": "same-origin",
    }
    if not widget:
        headers["X-Frame-Options"] = "DENY"
    if https:
        headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if path.startswith(_PRIVATE_PREFIXES):
        headers["Cache-Control"] = "no-store"
    return headers


def cors_origins(settings: Settings) -> list[str]:
    return [o.strip().rstrip("/") for o in settings.cors_origins.split(",") if o.strip()]
