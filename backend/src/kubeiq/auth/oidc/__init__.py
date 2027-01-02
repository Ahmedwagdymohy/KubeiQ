"""Sign in with the company's OpenID Connect provider (ADR 0039, building on ADR 0031).

``config`` holds what an admin saves, ``protocol`` talks to the provider, ``outbound`` is how this
server calls an address an admin typed, and ``accounts`` decides which KubeiQ user a person is. The
routes are in ``api/v1/oidc.py``.
"""
