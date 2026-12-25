"""Product modules (ADR 0006). Each product builds on the shared platform code and never imports
another product; ``registry.py`` lists them. ``insights/`` is not a product but two pages every
KubeiQ has. ``tests/test_products.py`` checks who imports whom."""
