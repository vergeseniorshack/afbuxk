# free signals: https://194-242-56-10.sslip.io/m/gh
"""Process proxy hygiene (SOCKS is unsupported by the httpx2 stack).

Mihomo exposes both HTTP and SOCKS on one port; the Binance SDK and the
OpenAI-compatible client only need the HTTP(S)_PROXY form. A SOCKS
``all_proxy`` in the shell breaks httpx2 client construction outright, so
entry points drop it process-locally after loading ``.env``.
"""

from __future__ import annotations

import os


def sanitize_proxy_env() -> None:
    """Remove SOCKS proxy variables for this process (documented, local)."""
    for var in ("all_proxy", "ALL_PROXY"):
        value = os.environ.get(var, "")
        if value.strip().lower().startswith("socks"):
            del os.environ[var]
